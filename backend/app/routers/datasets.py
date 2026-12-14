import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field as PydanticField
from sqlmodel import Session, select

from app.db import get_session
from app.models.adapter import TaskType
from app.models.dataset import Dataset, DatasetSource, DatasetTable
from app.models.finetune import FineTuneRunTable
from app.routers.projects import require_project
from app.services import dataset_versions as dv
from app.services.dataset_recipe import ColumnRoles, Recipe

router = APIRouter(prefix="/datasets", tags=["datasets"])


class DatasetCreate(BaseModel):
    """Client payload for creating a dataset. Server fills id and createdAt."""

    name: str
    task_type: TaskType = PydanticField(alias="taskType")
    source_type: DatasetSource = PydanticField(alias="sourceType")
    summary: str
    row_count: int = PydanticField(alias="rowCount", ge=0)
    label_column: str = PydanticField(default="label", alias="labelColumn")
    text_column: str = PydanticField(default="excerpt", alias="textColumn")
    rationale_column: str | None = PydanticField(
        default="rationale", alias="rationaleColumn"
    )
    project_id: str | None = PydanticField(default=None, alias="projectId")

    model_config = {"populate_by_name": True}


@router.get("", response_model=list[Dataset], response_model_by_alias=True)
def list_datasets(
    project: str | None = None, session: Session = Depends(get_session)
) -> list[Dataset]:
    query = select(DatasetTable)
    if project is not None:
        query = query.where(DatasetTable.project_id == project)
    rows = session.exec(query).all()
    return [_with_versions(session, row) for row in rows]


def _with_versions(session: Session, row: DatasetTable) -> Dataset:
    dataset = row.to_api()
    dataset.versions = [v.to_summary() for v in dv.versions_of(session, row.id)]
    return dataset


@router.get("/{dataset_id}", response_model=Dataset, response_model_by_alias=True)
def get_dataset(
    dataset_id: str, session: Session = Depends(get_session)
) -> Dataset:
    row = session.get(DatasetTable, dataset_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Dataset not found")
    return _with_versions(session, row)


@router.post(
    "",
    response_model=Dataset,
    response_model_by_alias=True,
    status_code=status.HTTP_201_CREATED,
)
def create_dataset(
    payload: DatasetCreate, session: Session = Depends(get_session)
) -> Dataset:
    require_project(session, payload.project_id)
    dataset = Dataset(
        id=f"ds_{uuid.uuid4().hex[:10]}",
        name=payload.name,
        taskType=payload.task_type,
        sourceType=payload.source_type,
        summary=payload.summary,
        rowCount=payload.row_count,
        labelColumn=payload.label_column,
        textColumn=payload.text_column,
        rationaleColumn=payload.rationale_column,
        projectId=payload.project_id,
        createdAt=datetime.now(timezone.utc),
    )
    row = DatasetTable.from_api(dataset)
    session.add(row)
    session.commit()
    session.refresh(row)
    return row.to_api()


@router.delete("/{dataset_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_dataset(
    dataset_id: str, session: Session = Depends(get_session)
) -> None:
    """Delete a dataset nothing was trained on.

    A dataset (any of its versions) behind a fine-tune run stays: the
    adapter it produced has to be able to say what it learned from.
    """
    row = session.get(DatasetTable, dataset_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Dataset not found")
    trained = session.exec(
        select(FineTuneRunTable).where(FineTuneRunTable.dataset_id == dataset_id)
    ).first()
    if trained is not None:
        raise HTTPException(
            status_code=409,
            detail=(
                f"Dataset {dataset_id} can't be deleted: fine-tune run "
                f"{trained.id} trained on it."
            ),
        )
    for version in dv.versions_of(session, dataset_id):
        session.delete(version)
    session.delete(row)
    session.commit()


# ── LabelLex webhook ─────────────────────────────────────────────────────
#
# LabelLex POSTs a project's labelled documents here when the user clicks
# "Publish to LoRA Forge" in LabelLex. The payload is materialised as one
# Dataset whose rows pair (full document text → formatted clause list).
# There is one dataset per LabelLex project (deterministic id keyed on
# project_id); each publish adds a new draft version to it, which an
# analyst reviews and freezes. Frozen versions are never overwritten.

class LabelLexAnnotation(BaseModel):
    """One labelled span as exported by LabelLex."""

    label: str
    text: str
    start_page: int = PydanticField(alias="startPage")
    end_page: int = PydanticField(alias="endPage")
    attributes: dict[str, Any] = PydanticField(default_factory=dict)

    model_config = {"populate_by_name": True}


class LabelLexDocument(BaseModel):
    id: int
    filename: str
    document_text: str = PydanticField(alias="documentText")
    annotations: list[LabelLexAnnotation] = PydanticField(default_factory=list)

    model_config = {"populate_by_name": True}


class LabelLexProject(BaseModel):
    id: int
    name: str


class LabelLexPayload(BaseModel):
    """Payload contract for LabelLex → LoRA Forge handoff (schema v1)."""

    source: str = "labellex"
    schema_version: int = PydanticField(default=1, alias="schemaVersion")
    project: LabelLexProject
    exported_at: datetime = PydanticField(alias="exportedAt")
    documents: list[LabelLexDocument]
    # Optional task override. Defaults to clause_extractor since that's
    # the headline use case; user can re-target via the task registry.
    task_type: str = PydanticField(default="clause_extractor", alias="taskType")

    model_config = {"populate_by_name": True}


def _format_clauses(annotations: list[LabelLexAnnotation]) -> str:
    """Render annotations as the completion side of a generator pair.

    One bulleted line per annotation: `- [<label>] page <N>: "<text>"`.
    Multi-page spans collapse to `page N–M`. Attributes are appended in
    parentheses when present so domain-specific schema (e.g. clause
    type, currency) survives the round-trip without inventing a separate
    column on the dataset.
    """
    lines: list[str] = []
    for ann in annotations:
        if ann.start_page == ann.end_page:
            page_anchor = f"page {ann.start_page}"
        else:
            page_anchor = f"page {ann.start_page}–{ann.end_page}"
        # Single-line, quote-safe span text. Real prospectus quotes can
        # contain newlines; flatten so each clause is one line.
        snippet = " ".join(ann.text.split())
        attr_suffix = ""
        if ann.attributes:
            pairs = ", ".join(f"{k}={v}" for k, v in ann.attributes.items())
            attr_suffix = f" ({pairs})"
        lines.append(f'- [{ann.label}] {page_anchor}: "{snippet}"{attr_suffix}')
    return "\n".join(lines)


@router.post(
    "/labellex-webhook",
    response_model=Dataset,
    response_model_by_alias=True,
)
def receive_labellex_export(
    payload: LabelLexPayload, session: Session = Depends(get_session)
) -> Dataset:
    """Materialise a LabelLex project export as a Dataset.

    One dataset per LabelLex project (keyed on `project.id`); every
    publish adds a new draft version to it instead of overwriting.
    """
    # Build one (document_text → formatted_clauses) row per labelled doc.
    # Documents with no annotations are skipped — they'd train the model
    # to emit empty clause lists, which would poison generation.
    rows: list[dict[str, Any]] = []
    skipped: list[str] = []
    for doc in payload.documents:
        if not doc.annotations:
            skipped.append(doc.filename)
            continue
        rows.append(
            {
                "rowId": f"ll_doc_{doc.id}",
                "document_text": doc.document_text,
                "formatted_clauses": _format_clauses(doc.annotations),
                "filename": doc.filename,
                "annotation_count": len(doc.annotations),
            }
        )

    summary_bits = [
        f"Imported from LabelLex project '{payload.project.name}' "
        f"(id={payload.project.id}) on "
        f"{payload.exported_at.isoformat(timespec='seconds')}.",
        f"{len(rows)} labelled document(s), "
        f"{sum(int(r['annotation_count']) for r in rows)} annotation(s).",
    ]
    if skipped:
        summary_bits.append(
            f"Skipped {len(skipped)} doc(s) with zero annotations: "
            + ", ".join(skipped[:5])
            + ("…" if len(skipped) > 5 else "")
        )

    dataset_id = f"ds_ll_p{payload.project.id}"
    summary = " ".join(summary_bits)
    existing = session.get(DatasetTable, dataset_id)
    if existing is None:
        existing = DatasetTable.from_api(
            Dataset(
                id=dataset_id,
                name=f"{payload.project.name} (LabelLex)",
                taskType=payload.task_type,  # type: ignore[arg-type]
                sourceType="external",
                summary=summary,
                rowCount=0,
                rows=[],
                textColumn="document_text",
                labelColumn="formatted_clauses",
                rationaleColumn=None,
                createdAt=datetime.now(timezone.utc),
            )
        )
        session.add(existing)
        session.flush()
    else:
        # Frozen versions stay as they are; the dataset's description
        # follows the latest publish.
        existing.name = f"{payload.project.name} (LabelLex)"
        existing.summary = summary
        session.add(existing)

    # Each publish lands as a new draft version of the same dataset, to be
    # reviewed and frozen; nothing earlier is overwritten.
    dv.create_draft(
        session,
        existing,
        source={
            "kind": "labellex",
            "labellexProjectId": payload.project.id,
            "labellexProject": payload.project.name,
            "exportedAt": payload.exported_at.isoformat(timespec="seconds"),
            "schemaVersion": payload.schema_version,
            "skippedDocuments": skipped,
            "fingerprint": dv.audit.sha256_text(dv.audit.canonical_json(rows)),
            "rowsRead": len(rows),
        },
        columns=["rowId", "document_text", "formatted_clauses", "filename", "annotation_count"],
        rows=rows,
        actor=f"LabelLex: {payload.project.name}",
        recipe=Recipe(
            roles=ColumnRoles(
                text="document_text",
                label="formatted_clauses",
                rationale=None,
                rowId="rowId",
            )
        ),
        note=f"Published from LabelLex on {payload.exported_at.isoformat(timespec='seconds')}.",
    )
    session.commit()
    session.refresh(existing)
    return _with_versions(session, existing)
