import re
import uuid
from collections import Counter
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from pydantic import Field as PydanticField
from sqlmodel import Session, select

from app.db import get_session
from app.models.failure_ontology import (
    FailureOntology,
    FailureOntologyTable,
    FailureOntologyWrite,
)
from app.models.run import RunTable
from app.models.workflow import WorkflowTable
from app.routers.projects import require_project

router = APIRouter(prefix="/failure-ontologies", tags=["failure-ontologies"])

_ID_RE = re.compile(r"^[a-z][a-z0-9_]*$")


def _slugify(name: str) -> str:
    cleaned = re.sub(r"[^a-z0-9_]+", "_", name.lower()).strip("_")
    if not cleaned or not cleaned[0].isalpha():
        cleaned = f"fo_{cleaned}" if cleaned else f"fo_{uuid.uuid4().hex[:8]}"
    return cleaned


def _validate_tree(payload: FailureOntologyWrite) -> None:
    if not payload.name.strip():
        raise HTTPException(status_code=422, detail="An ontology needs a name.")
    ids = [m.id for m in payload.modes]
    dupes = sorted({i for i in ids if ids.count(i) > 1})
    if dupes:
        raise HTTPException(status_code=422, detail=f"Duplicate mode ids: {dupes}")
    by_id = {m.id: m for m in payload.modes}
    for m in payload.modes:
        if not m.id.strip():
            raise HTTPException(status_code=422, detail="Every mode needs an id.")
        if not m.label.strip():
            raise HTTPException(
                status_code=422, detail=f"Mode {m.id!r} has an empty label."
            )
        if m.parent_id is not None and m.parent_id not in by_id:
            raise HTTPException(
                status_code=422,
                detail=f"Mode {m.label!r} points at a parent that is not in this ontology.",
            )
    # A failure mode can't be its own ancestor: the tree is read as
    # "category → sub-category", and a loop has no category.
    for m in payload.modes:
        seen: set[str] = set()
        current = m
        while current.parent_id is not None:
            if current.id in seen:
                raise HTTPException(
                    status_code=422,
                    detail=f"Mode {m.label!r} is part of a cycle; the ontology must be a tree.",
                )
            seen.add(current.id)
            current = by_id[current.parent_id]


def _content(o: FailureOntology | FailureOntologyWrite) -> tuple:
    """What a version covers. Node positions are layout, not vocabulary."""
    return (
        o.name.strip(),
        o.description.strip(),
        tuple(
            sorted(
                (m.id, m.label.strip(), m.description.strip(), m.parent_id or "")
                for m in o.modes
            )
        ),
    )


def _next_version(version: str) -> str:
    try:
        return str(int(version) + 1)
    except ValueError:
        return f"{version}.1"


@router.get("", response_model=list[FailureOntology], response_model_by_alias=True)
def list_ontologies(
    project: str | None = None,
    shared: bool = False,
    session: Session = Depends(get_session),
) -> list[FailureOntology]:
    """`?project=X` lists X's ontologies; add `&shared=true` to include
    the shared ones too (everything a workflow in X may bind)."""
    rows = session.exec(select(FailureOntologyTable)).all()
    if project is not None:
        rows = [
            r
            for r in rows
            if r.project_id == project or (shared and r.project_id is None)
        ]
    return sorted((r.to_api() for r in rows), key=lambda o: o.name.lower())


@router.get(
    "/{ontology_id}", response_model=FailureOntology, response_model_by_alias=True
)
def get_ontology(
    ontology_id: str, session: Session = Depends(get_session)
) -> FailureOntology:
    row = session.get(FailureOntologyTable, ontology_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Failure ontology not found")
    return row.to_api()


@router.post(
    "",
    response_model=FailureOntology,
    response_model_by_alias=True,
    status_code=status.HTTP_201_CREATED,
)
def create_ontology(
    payload: FailureOntologyWrite, session: Session = Depends(get_session)
) -> FailureOntology:
    _validate_tree(payload)
    require_project(session, payload.project_id)
    ontology_id = (payload.id or _slugify(payload.name)).strip().lower()
    if not _ID_RE.match(ontology_id):
        raise HTTPException(
            status_code=422,
            detail="Ontology id must match ^[a-z][a-z0-9_]*$.",
        )
    if session.get(FailureOntologyTable, ontology_id) is not None:
        raise HTTPException(
            status_code=409, detail=f"Failure ontology {ontology_id!r} already exists."
        )
    now = datetime.now(timezone.utc)
    ontology = FailureOntology(
        id=ontology_id,
        name=payload.name.strip(),
        description=payload.description.strip(),
        version="1",
        projectId=payload.project_id,
        modes=payload.modes,
        createdAt=now,
        updatedAt=now,
    )
    row = FailureOntologyTable.from_api(ontology)
    session.add(row)
    session.commit()
    session.refresh(row)
    return row.to_api()


@router.put(
    "/{ontology_id}", response_model=FailureOntology, response_model_by_alias=True
)
def replace_ontology(
    ontology_id: str,
    payload: FailureOntologyWrite,
    session: Session = Depends(get_session),
) -> FailureOntology:
    row = session.get(FailureOntologyTable, ontology_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Failure ontology not found")
    if payload.id is not None and payload.id != ontology_id:
        raise HTTPException(status_code=400, detail="Ontology id mismatch")
    _validate_tree(payload)
    current = row.to_api()
    new_ids = {m.id for m in payload.modes}
    # Removing a mode a workflow node scopes to would leave that node
    # pointing at nothing; make the analyst unbind it first.
    for wf in session.exec(select(WorkflowTable)).all():
        for node in wf.to_api().nodes:
            if node.failure_ontology_id != ontology_id:
                continue
            gone = [m for m in node.failure_mode_scope if m not in new_ids]
            if gone:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"Node {node.label!r} in workflow {wf.name!r} is scoped to "
                        f"mode(s) {gone}; remove them from that node first."
                    ),
                )
    changed = _content(current) != _content(payload)
    updated = FailureOntology(
        id=ontology_id,
        name=payload.name.strip(),
        description=payload.description.strip(),
        version=_next_version(current.version) if changed else current.version,
        # Ownership is not vocabulary: moving goes through /projects/move.
        projectId=current.project_id,
        modes=payload.modes,
        createdAt=current.created_at,
        updatedAt=datetime.now(timezone.utc),
    )
    fresh = FailureOntologyTable.from_api(updated)
    row.name = fresh.name
    row.description = fresh.description
    row.version = fresh.version
    row.modes = fresh.modes
    row.updated_at = fresh.updated_at
    session.add(row)
    session.commit()
    session.refresh(row)
    return row.to_api()


@router.delete("/{ontology_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_ontology(ontology_id: str, session: Session = Depends(get_session)) -> None:
    row = session.get(FailureOntologyTable, ontology_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Failure ontology not found")
    users = [
        f"{wf.name} / {node.label}"
        for wf in session.exec(select(WorkflowTable)).all()
        for node in wf.to_api().nodes
        if node.failure_ontology_id == ontology_id
    ]
    if users:
        raise HTTPException(
            status_code=409,
            detail=f"Still bound to workflow node(s): {', '.join(users)}. Unbind them first.",
        )
    # Past review tags keep their own copy of label, path and version, so
    # deleting the ontology does not alter any run record.
    session.delete(row)
    session.commit()


class ModeCount(BaseModel):
    mode_id: str = PydanticField(alias="modeId")
    count: int

    model_config = {"populate_by_name": True}


class NodeModeCount(BaseModel):
    workflow_id: str = PydanticField(alias="workflowId")
    node_id: str = PydanticField(alias="nodeId")
    node_label: str = PydanticField(alias="nodeLabel")
    mode_id: str = PydanticField(alias="modeId")
    mode_label: str = PydanticField(alias="modeLabel")
    count: int

    model_config = {"populate_by_name": True}


class OntologyStats(BaseModel):
    """How often reviewers used each mode: where the errors cluster."""

    reviewed_runs: int = PydanticField(alias="reviewedRuns")
    total_tags: int = PydanticField(alias="totalTags")
    by_mode: list[ModeCount] = PydanticField(alias="byMode")
    by_node: list[NodeModeCount] = PydanticField(alias="byNode")

    model_config = {"populate_by_name": True}


@router.get(
    "/{ontology_id}/stats", response_model=OntologyStats, response_model_by_alias=True
)
def ontology_stats(
    ontology_id: str, session: Session = Depends(get_session)
) -> OntologyStats:
    if session.get(FailureOntologyTable, ontology_id) is None:
        raise HTTPException(status_code=404, detail="Failure ontology not found")
    by_mode: Counter[str] = Counter()
    by_node: Counter[tuple[str, str, str, str, str]] = Counter()
    reviewed = 0
    for run in session.exec(select(RunTable)).all():
        tags = [
            t
            for t in ((run.review or {}).get("failure_tags") or [])
            if t.get("ontology_id") == ontology_id
        ]
        if not tags:
            continue
        reviewed += 1
        for t in tags:
            by_mode[t["mode_id"]] += 1
            by_node[
                (run.workflow_id, t["node_id"], t["node_label"], t["mode_id"], t["mode_label"])
            ] += 1
    return OntologyStats(
        reviewedRuns=reviewed,
        totalTags=sum(by_mode.values()),
        byMode=[ModeCount(modeId=k, count=v) for k, v in by_mode.most_common()],
        byNode=[
            NodeModeCount(
                workflowId=wf, nodeId=nid, nodeLabel=nl, modeId=mid, modeLabel=ml, count=c
            )
            for (wf, nid, nl, mid, ml), c in by_node.most_common()
        ],
    )
