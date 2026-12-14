"""Dataset version routes: import, recipe, preview, freeze, compare.

A dataset's content arrives as a draft version (upload, paste, derive
from a frozen version, or signed-off review outcomes), is shaped by its
recipe, previewed, and frozen. See `app.services.dataset_versions`.
"""

from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from pydantic import BaseModel, ValidationError
from pydantic import Field as PydanticField
from sqlmodel import Session, select

from app.db import get_session
from app.models.adapter import AdapterTable
from app.models.dataset import DatasetTable
from app.models.dataset_version import (
    DatasetVersion,
    DatasetVersionSummary,
    DatasetVersionTable,
)
from app.models.finetune import FineTuneRunTable
from app.services import dataset_versions as dv
from app.services import ledger
from app.services.dataset_ingest import IngestError, ingest, ingest_pasted
from app.services.dataset_recipe import Recipe
from app.services.reviewed_runs import reviewed_run_rows

router = APIRouter(prefix="/datasets", tags=["dataset versions"])


def _dataset(session: Session, dataset_id: str) -> DatasetTable:
    row = session.get(DatasetTable, dataset_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Dataset not found")
    return row


def _version(session: Session, dataset_id: str, version_id: str) -> DatasetVersionTable:
    _dataset(session, dataset_id)
    try:
        return dv.get_version(session, dataset_id, version_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


def _recipe(payload: dict[str, Any]) -> Recipe:
    try:
        return Recipe.model_validate(payload)
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=exc.errors(include_url=False)) from exc


def _with_preview(session: Session, row: DatasetVersionTable) -> dict[str, Any]:
    out = row.to_api().model_dump(by_alias=True, mode="json")
    out["sourceRows"] = list(row.source_rows or [])[:20]
    if row.status == "draft":
        try:
            out["preview"] = dv.preview(session, row)
        except dv.VersionError as exc:
            out["preview"] = {"error": str(exc)}
    return out


@router.get("/{dataset_id}/versions", response_model=list[DatasetVersionSummary], response_model_by_alias=True)
def list_versions(dataset_id: str, session: Session = Depends(get_session)) -> list[DatasetVersionSummary]:
    _dataset(session, dataset_id)
    return [v.to_summary() for v in dv.versions_of(session, dataset_id)]


@router.get("/{dataset_id}/versions/{version_id}")
def get_version(dataset_id: str, version_id: str, session: Session = Depends(get_session)) -> dict[str, Any]:
    """A version with, for a draft, a preview of what freezing would store."""
    row = _version(session, dataset_id, version_id)
    out = _with_preview(session, row)
    if row.status == "frozen":
        out["verified"] = dv.verify(row)
    return out


@router.get("/{dataset_id}/versions/{version_id}/rows")
def version_rows(
    dataset_id: str,
    version_id: str,
    split: str | None = None,
    offset: int = 0,
    limit: int = 100,
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    """Finished rows of a frozen version, each with its split."""
    row = _version(session, dataset_id, version_id)
    if row.status != "frozen":
        raise HTTPException(status_code=409, detail="A draft has no finished rows yet; use the preview.")
    splits = row.splits or {}
    rows = [{**r, "_split": splits.get(r.get("rowId"))} for r in row.rows or []]
    if split:
        rows = [r for r in rows if r["_split"] == split]
    limit = max(1, min(limit, 1000))
    return {"total": len(rows), "rows": rows[offset : offset + limit]}


@router.post("/{dataset_id}/versions/upload", status_code=status.HTTP_201_CREATED)
async def upload_version(
    dataset_id: str,
    file: UploadFile = File(...),
    sheet: str | None = Form(default=None),
    header_row: int = Form(default=1, alias="headerRow", ge=1),
    actor: str | None = Form(default=None),
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    """Read a CSV / TSV / JSONL / JSON / XLSX / Parquet file into a new draft."""
    dataset = _dataset(session, dataset_id)
    data = await file.read()
    try:
        parsed = ingest(file.filename or "upload", data, sheet=sheet, header_row=header_row)
    except IngestError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    row = dv.create_draft(
        session,
        dataset,
        source={
            "kind": "upload",
            "filename": file.filename,
            "format": parsed.format,
            "sheet": parsed.sheet,
            "headerRow": header_row,
            "fingerprint": parsed.fingerprint,
            "rowsRead": len(parsed.rows),
        },
        columns=parsed.columns,
        rows=parsed.rows,
        actor=actor,
    )
    session.commit()
    session.refresh(row)
    return _with_preview(session, row)


class PasteBody(BaseModel):
    text: str
    actor: str | None = None


@router.post("/{dataset_id}/versions/paste", status_code=status.HTTP_201_CREATED)
def paste_version(dataset_id: str, payload: PasteBody, session: Session = Depends(get_session)) -> dict[str, Any]:
    """Rows pasted from a spreadsheet (tab or comma separated, header first)."""
    dataset = _dataset(session, dataset_id)
    try:
        parsed = ingest_pasted(payload.text)
    except IngestError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    row = dv.create_draft(
        session,
        dataset,
        source={"kind": "paste", "fingerprint": parsed.fingerprint, "rowsRead": len(parsed.rows)},
        columns=parsed.columns,
        rows=parsed.rows,
        actor=payload.actor,
    )
    session.commit()
    session.refresh(row)
    return _with_preview(session, row)


class DeriveBody(BaseModel):
    from_version_id: str = PydanticField(alias="fromVersionId")
    actor: str | None = None

    model_config = {"populate_by_name": True}


@router.post("/{dataset_id}/versions/derive", status_code=status.HTTP_201_CREATED)
def derive_version(dataset_id: str, payload: DeriveBody, session: Session = Depends(get_session)) -> dict[str, Any]:
    """A new draft starting from a frozen version; its test rows stay test."""
    dataset = _dataset(session, dataset_id)
    parent = _version(session, dataset_id, payload.from_version_id)
    try:
        row = dv.derive_draft(session, dataset, parent, payload.actor)
    except dv.VersionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    session.commit()
    session.refresh(row)
    return _with_preview(session, row)


class FromRunsBody(BaseModel):
    actor: str | None = None
    workflow_id: str | None = PydanticField(default=None, alias="workflowId")
    project_id: str | None = PydanticField(default=None, alias="projectId")

    model_config = {"populate_by_name": True}


@router.post("/{dataset_id}/versions/from-runs", status_code=status.HTTP_201_CREATED)
def version_from_runs(dataset_id: str, payload: FromRunsBody, session: Session = Depends(get_session)) -> dict[str, Any]:
    """A draft built from signed-off decision runs (see services.reviewed_runs)."""
    dataset = _dataset(session, dataset_id)
    built = reviewed_run_rows(session, workflow_id=payload.workflow_id, project_id=payload.project_id)
    if not built.rows:
        detail = "No approved, non-voided decision runs with readable documents were found."
        if built.skipped:
            detail += f" Skipped {len(built.skipped)}: " + "; ".join(
                f"{s['runId']}: {s['reason']}" for s in built.skipped[:5]
            )
        raise HTTPException(status_code=422, detail=detail)
    recipe = Recipe(
        roles={  # type: ignore[arg-type]
            "text": "document_text",
            "label": "decision",
            "rationale": "reviewNote",
            "rowId": "rowId",
        },
        split={"strategy": "group", "groupColumn": "documentSha256"},  # type: ignore[arg-type]
    )
    row = dv.create_draft(
        session,
        dataset,
        source={
            "kind": "reviewed_runs",
            "workflowId": payload.workflow_id,
            "projectId": payload.project_id,
            "runIds": [r["runId"] for r in built.rows],
            "skipped": built.skipped,
            "fingerprint": built.fingerprint,
            "rowsRead": len(built.rows),
        },
        columns=built.columns,
        rows=built.rows,
        actor=payload.actor,
        recipe=recipe,
    )
    session.commit()
    session.refresh(row)
    return _with_preview(session, row)


@router.put("/{dataset_id}/versions/{version_id}/recipe")
def save_recipe(
    dataset_id: str, version_id: str, payload: dict[str, Any], session: Session = Depends(get_session)
) -> dict[str, Any]:
    """Replace a draft's recipe and return the new preview."""
    row = _version(session, dataset_id, version_id)
    recipe = _recipe(payload)
    try:
        dv.set_recipe(row, recipe)
        result = dv.preview(session, row, recipe)
    except dv.VersionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    session.add(row)
    session.commit()
    return result


@router.post("/{dataset_id}/versions/{version_id}/preview")
def preview_recipe(
    dataset_id: str,
    version_id: str,
    payload: dict[str, Any] | None = None,
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    """What a recipe would produce, without saving it."""
    row = _version(session, dataset_id, version_id)
    recipe = _recipe(payload) if payload else None
    try:
        return dv.preview(session, row, recipe)
    except dv.VersionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


class FreezeBody(BaseModel):
    actor: str
    note: str = ""


@router.post("/{dataset_id}/versions/{version_id}/freeze", response_model=DatasetVersion, response_model_by_alias=True)
def freeze_version(
    dataset_id: str, version_id: str, payload: FreezeBody, session: Session = Depends(get_session)
) -> DatasetVersion:
    row = _version(session, dataset_id, version_id)
    try:
        dv.freeze(session, row, actor=payload.actor, note=payload.note.strip())
    except ValueError as exc:
        code = 409 if isinstance(exc, dv.VersionError) else 422
        raise HTTPException(status_code=code, detail=str(exc)) from exc
    session.commit()
    session.refresh(row)
    return row.to_api()


@router.delete("/{dataset_id}/versions/{version_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_version(dataset_id: str, version_id: str, session: Session = Depends(get_session)) -> None:
    """Drafts can be thrown away; frozen versions stay."""
    row = _version(session, dataset_id, version_id)
    if row.status != "draft":
        raise HTTPException(status_code=409, detail="Frozen versions can't be deleted.")
    session.delete(row)
    session.commit()


@router.get("/{dataset_id}/versions/{version_id}/history")
def version_history(dataset_id: str, version_id: str, session: Session = Depends(get_session)) -> list[dict[str, Any]]:
    _version(session, dataset_id, version_id)
    return [e.model_dump(by_alias=True, mode="json") for e in ledger.entries_for(session, version_id)]


@router.get("/{dataset_id}/versions/{version_id}/used-by")
def version_used_by(dataset_id: str, version_id: str, session: Session = Depends(get_session)) -> list[dict[str, Any]]:
    """Fine-tune runs that trained on this version, and their adapters."""
    _version(session, dataset_id, version_id)
    runs = session.exec(
        select(FineTuneRunTable).where(FineTuneRunTable.dataset_version_id == version_id)
    ).all()
    out = []
    for run in runs:
        adapter = session.get(AdapterTable, run.produced_adapter_id) if run.produced_adapter_id else None
        out.append(
            {
                "fineTuneRunId": run.id,
                "status": run.status,
                "adapterId": run.produced_adapter_id,
                "adapterName": adapter.name if adapter else None,
                "adapterStatus": adapter.status if adapter else None,
            }
        )
    return out


@router.get("/{dataset_id}/versions/{version_id}/diff/{other_id}")
def diff_versions(
    dataset_id: str, version_id: str, other_id: str, session: Session = Depends(get_session)
) -> dict[str, Any]:
    """What changed from `version_id` to `other_id`, matched by row id."""
    a = _version(session, dataset_id, version_id)
    b = _version(session, dataset_id, other_id)

    def finished(v: DatasetVersionTable) -> tuple[list[dict[str, Any]], dict[str, str], str]:
        if v.status == "frozen":
            return list(v.rows or []), dict(v.splits or {}), (v.roles or {}).get("label", "label")
        recipe, result = dv.run_recipe(session, v)
        return result.rows, dict(result.splits or {}), recipe.roles.label

    rows_a, splits_a, label_a = finished(a)
    rows_b, splits_b, label_b = finished(b)
    by_a = {r["rowId"]: r for r in rows_a}
    by_b = {r["rowId"]: r for r in rows_b}
    added = sorted(set(by_b) - set(by_a))
    removed = sorted(set(by_a) - set(by_b))
    common = sorted(set(by_a) & set(by_b))
    relabelled = [
        {"rowId": rid, "from": by_a[rid].get(label_a), "to": by_b[rid].get(label_b)}
        for rid in common
        if by_a[rid].get(label_a) != by_b[rid].get(label_b)
    ]
    changed = [rid for rid in common if by_a[rid] != by_b[rid]]
    test_a = {rid for rid, s in splits_a.items() if s == "test"}
    test_b = {rid for rid, s in splits_b.items() if s == "test"}
    return {
        "from": {"id": a.id, "version": a.version},
        "to": {"id": b.id, "version": b.version},
        "added": added,
        "removed": removed,
        "relabelled": relabelled,
        "changed": changed,
        "testRowsChanged": len(test_a ^ test_b),
    }
