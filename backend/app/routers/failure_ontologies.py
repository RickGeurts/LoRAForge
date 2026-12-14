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
    FailureMode,
    FailureOntology,
    FailureOntologyTable,
    FailureOntologyVersionTable,
    FailureOntologyWrite,
)
from app.models.run import RunTable
from app.models.workflow import WorkflowTable
from app.routers.projects import require_project
from app.services import failure_layers

router = APIRouter(prefix="/failure-ontologies", tags=["failure-ontologies"])

_ID_RE = re.compile(r"^[a-z][a-z0-9_]*$")


def _slugify(name: str) -> str:
    cleaned = re.sub(r"[^a-z0-9_]+", "_", name.lower()).strip("_")
    if not cleaned or not cleaned[0].isalpha():
        cleaned = f"fo_{cleaned}" if cleaned else f"fo_{uuid.uuid4().hex[:8]}"
    return cleaned


def _validate_tree(
    payload: FailureOntologyWrite, inherited: list[FailureMode] | None = None
) -> None:
    if not payload.name.strip():
        raise HTTPException(status_code=422, detail="An ontology needs a name.")
    ids = [m.id for m in payload.modes]
    dupes = sorted({i for i in ids if ids.count(i) > 1})
    if dupes:
        raise HTTPException(status_code=422, detail=f"Duplicate mode ids: {dupes}")
    generic = {m.id: m for m in inherited or []}
    # A project layer can't redefine a generic mode: same id would rename
    # or move it under the project's name.
    clash = sorted(i for i in ids if i in generic)
    if clash:
        raise HTTPException(
            status_code=422,
            detail=(
                f"Mode id(s) {clash} belong to the generic layer. A project "
                "layer can add modes under them but can't redefine them."
            ),
        )
    by_id = {m.id: m for m in payload.modes}
    for m in payload.modes:
        if not m.id.strip():
            raise HTTPException(status_code=422, detail="Every mode needs an id.")
        if not m.label.strip():
            raise HTTPException(
                status_code=422, detail=f"Mode {m.id!r} has an empty label."
            )
        if m.parent_id is not None and m.parent_id not in by_id and m.parent_id not in generic:
            raise HTTPException(
                status_code=422,
                detail=f"Mode {m.label!r} points at a parent that is not in this ontology.",
            )
    # A failure mode can't be its own ancestor: the tree is read as
    # "category → sub-category", and a loop has no category.
    for m in payload.modes:
        seen: set[str] = set()
        current = m
        # A generic parent ends the walk: the generic tree is checked
        # when the generic layer itself is saved.
        while current.parent_id is not None and current.parent_id in by_id:
            if current.id in seen:
                raise HTTPException(
                    status_code=422,
                    detail=f"Mode {m.label!r} is part of a cycle; the ontology must be a tree.",
                )
            seen.add(current.id)
            current = by_id[current.parent_id]


def _content(
    o: FailureOntology | FailureOntologyWrite,
    extends: tuple[str | None, str | None] | None = None,
) -> tuple:
    """What a version covers. Node positions are layout, not vocabulary;
    the pinned generic version is vocabulary (it changes the tree)."""
    return (
        o.name.strip(),
        o.description.strip(),
        extends if extends is not None else (o.extends_id, o.extends_version),
        tuple(
            sorted(
                (m.id, m.label.strip(), m.description.strip(), m.parent_id or "")
                for m in o.modes
            )
        ),
    )


def _resolve_extends(
    session: Session, ontology_id: str | None, extends_id: str | None, extends_version: str | None
) -> tuple[str | None, str | None, list[FailureMode]]:
    """Check a requested generic layer and pin; return (id, version, modes)."""
    if not extends_id:
        return None, None, []
    base = session.get(FailureOntologyTable, extends_id)
    if base is None:
        raise HTTPException(
            status_code=422, detail=f"Generic layer {extends_id!r} does not exist."
        )
    if base.id == ontology_id:
        raise HTTPException(status_code=422, detail="An ontology can't extend itself.")
    if base.project_id is not None:
        raise HTTPException(
            status_code=422,
            detail=(
                f"{base.name!r} belongs to a project. Only a shared (generic) "
                "ontology can be extended."
            ),
        )
    if base.extends_id is not None:
        raise HTTPException(
            status_code=422,
            detail=(
                f"{base.name!r} is itself a project layer. Extend the generic "
                "layer it is built on instead; there are two layers, no more."
            ),
        )
    if ontology_id and failure_layers.layers_extending(session, ontology_id):
        raise HTTPException(
            status_code=422,
            detail="Other ontologies extend this one, so it can't extend another.",
        )
    version = extends_version or base.version
    if failure_layers.snapshot(session, base.id, version) is None:
        raise HTTPException(
            status_code=422,
            detail=f"Version {version} of {base.name!r} is not on record.",
        )
    return base.id, version, failure_layers.inherited_modes(session, base.id, version)


def _layout_for(payload: FailureOntologyWrite, inherited: list[FailureMode]) -> dict:
    """Keep positions only for generic modes the layer actually inherits."""
    ids = {m.id for m in inherited}
    return {k: v for k, v in payload.inherited_layout.items() if k in ids}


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
    return sorted(
        (failure_layers.resolve(session, r) for r in rows), key=lambda o: o.name.lower()
    )


@router.get(
    "/{ontology_id}", response_model=FailureOntology, response_model_by_alias=True
)
def get_ontology(
    ontology_id: str, session: Session = Depends(get_session)
) -> FailureOntology:
    row = session.get(FailureOntologyTable, ontology_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Failure ontology not found")
    return failure_layers.resolve(session, row)


@router.get(
    "/{ontology_id}/versions/{version}",
    response_model=FailureOntology,
    response_model_by_alias=True,
)
def get_ontology_version(
    ontology_id: str, version: str, session: Session = Depends(get_session)
) -> FailureOntology:
    """A past version's vocabulary, both layers (no layout)."""
    snap = failure_layers.snapshot(session, ontology_id, version)
    if snap is None:
        raise HTTPException(status_code=404, detail="That version is not on record")
    return FailureOntology(
        id=ontology_id,
        name=snap.name,
        description=snap.description,
        version=version,
        extendsId=snap.extends_id,
        extendsVersion=snap.extends_version,
        modes=snap.modes_api(),
        inheritedModes=failure_layers.inherited_modes(
            session, snap.extends_id, snap.extends_version
        ),
        createdAt=snap.created_at,
        updatedAt=snap.created_at,
    )


@router.post(
    "",
    response_model=FailureOntology,
    response_model_by_alias=True,
    status_code=status.HTTP_201_CREATED,
)
def create_ontology(
    payload: FailureOntologyWrite, session: Session = Depends(get_session)
) -> FailureOntology:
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
    extends_id, extends_version, inherited = _resolve_extends(
        session, ontology_id, payload.extends_id, payload.extends_version
    )
    _validate_tree(payload, inherited)
    now = datetime.now(timezone.utc)
    ontology = FailureOntology(
        id=ontology_id,
        name=payload.name.strip(),
        description=payload.description.strip(),
        version="1",
        projectId=payload.project_id,
        extendsId=extends_id,
        extendsVersion=extends_version,
        modes=payload.modes,
        inheritedLayout=_layout_for(payload, inherited),
        createdAt=now,
        updatedAt=now,
    )
    row = FailureOntologyTable.from_api(ontology)
    session.add(row)
    failure_layers.record_version(session, ontology)
    session.commit()
    session.refresh(row)
    return failure_layers.resolve(session, row)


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
    current = row.to_api()
    # A client that doesn't mention the generic layer keeps the current
    # pin; detaching or re-pinning has to be asked for.
    if "extends_id" in payload.model_fields_set:
        requested = (payload.extends_id, payload.extends_version)
    else:
        requested = (
            current.extends_id,
            payload.extends_version
            if "extends_version" in payload.model_fields_set
            else current.extends_version,
        )
    extends_id, extends_version, inherited = _resolve_extends(
        session, ontology_id, *requested
    )
    _validate_tree(payload, inherited)
    new_ids = {m.id for m in payload.modes} | {m.id for m in inherited}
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
    changed = _content(current) != _content(payload, (extends_id, extends_version))
    updated = FailureOntology(
        id=ontology_id,
        name=payload.name.strip(),
        description=payload.description.strip(),
        version=_next_version(current.version) if changed else current.version,
        # Ownership is not vocabulary: moving goes through /projects/move.
        projectId=current.project_id,
        extendsId=extends_id,
        extendsVersion=extends_version,
        modes=payload.modes,
        inheritedLayout=_layout_for(payload, inherited),
        createdAt=current.created_at,
        updatedAt=datetime.now(timezone.utc),
    )
    fresh = FailureOntologyTable.from_api(updated)
    row.name = fresh.name
    row.description = fresh.description
    row.version = fresh.version
    row.extends_id = fresh.extends_id
    row.extends_version = fresh.extends_version
    row.modes = fresh.modes
    row.inherited_layout = fresh.inherited_layout
    row.updated_at = fresh.updated_at
    session.add(row)
    failure_layers.record_version(session, updated)
    session.commit()
    session.refresh(row)
    return failure_layers.resolve(session, row)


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
    layers = failure_layers.layers_extending(session, ontology_id)
    if layers:
        raise HTTPException(
            status_code=409,
            detail=(
                "Project layers are built on this generic layer: "
                f"{', '.join(r.name for r in layers)}. Detach or delete them first."
            ),
        )
    # Past review tags keep their own copy of label, path and version, so
    # deleting the ontology does not alter any run record.
    for snap in session.exec(
        select(FailureOntologyVersionTable).where(
            FailureOntologyVersionTable.ontology_id == ontology_id
        )
    ).all():
        session.delete(snap)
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


class ProjectModeCount(BaseModel):
    # None = runs of a workflow that has no project.
    project_id: str | None = PydanticField(alias="projectId")
    mode_id: str = PydanticField(alias="modeId")
    count: int

    model_config = {"populate_by_name": True}


class OntologyStats(BaseModel):
    """How often reviewers used each mode: where the errors cluster.

    For a generic layer this includes tags made through the project
    layers built on it, each counted at the generic mode it falls under,
    so projects can be compared in the shared vocabulary (`byProject`).
    """

    reviewed_runs: int = PydanticField(alias="reviewedRuns")
    total_tags: int = PydanticField(alias="totalTags")
    by_mode: list[ModeCount] = PydanticField(alias="byMode")
    by_node: list[NodeModeCount] = PydanticField(alias="byNode")
    by_project: list[ProjectModeCount] = PydanticField(
        default_factory=list, alias="byProject"
    )

    model_config = {"populate_by_name": True}


def _generic_ancestor(tree: FailureOntology, mode_id: str, generic_ids: set[str]) -> str | None:
    """The nearest mode at or above `mode_id` that is in the generic layer."""
    by_id = {m.id: m for m in tree.modes}
    current = by_id.get(mode_id)
    seen: set[str] = set()
    while current is not None and current.id not in seen:
        if current.id in generic_ids:
            return current.id
        seen.add(current.id)
        current = by_id.get(current.parent_id) if current.parent_id else None
    return None


@router.get(
    "/{ontology_id}/stats", response_model=OntologyStats, response_model_by_alias=True
)
def ontology_stats(
    ontology_id: str, session: Session = Depends(get_session)
) -> OntologyStats:
    row = session.get(FailureOntologyTable, ontology_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Failure ontology not found")
    layer_ids = {r.id for r in failure_layers.layers_extending(session, ontology_id)}
    # Every generic mode id ever on record, so a tag made against an older
    # pinned version still rolls up.
    generic_ids = {
        m["id"]
        for snap in session.exec(
            select(FailureOntologyVersionTable).where(
                FailureOntologyVersionTable.ontology_id == ontology_id
            )
        ).all()
        for m in snap.modes or []
    } | {m["id"] for m in row.modes or []}
    trees: dict[tuple[str, str], FailureOntology | None] = {}
    labels: dict[str, str] = {}
    for snap_mode in failure_layers.resolve(session, row).all_modes():
        labels[snap_mode.id] = snap_mode.label
    workflow_projects = {
        wf.id: wf.project_id for wf in session.exec(select(WorkflowTable)).all()
    }

    by_mode: Counter[str] = Counter()
    by_node: Counter[tuple[str, str, str, str, str]] = Counter()
    by_project: Counter[tuple[str | None, str]] = Counter()
    reviewed = 0
    for run in session.exec(select(RunTable)).all():
        counted: list[tuple[dict, str, str]] = []
        for t in (run.review or {}).get("failure_tags") or []:
            if t.get("ontology_id") == ontology_id:
                counted.append((t, t["mode_id"], t["mode_label"]))
            elif t.get("ontology_id") in layer_ids:
                # Roll a project layer's tag up to the generic mode it
                # falls under, in the tree as it stood when it was made.
                key = (t["ontology_id"], t["ontology_version"])
                if key not in trees:
                    trees[key] = failure_layers.effective_at(session, *key)
                tree = trees[key]
                if tree is None or tree.extends_id != ontology_id:
                    continue
                gid = _generic_ancestor(tree, t["mode_id"], generic_ids)
                if gid is None:
                    continue
                label = labels.get(gid) or next(
                    (m.label for m in tree.modes if m.id == gid), gid
                )
                counted.append((t, gid, label))
        if not counted:
            continue
        reviewed += 1
        project = run.project_id or workflow_projects.get(run.workflow_id)
        for t, mode_id, mode_label in counted:
            by_mode[mode_id] += 1
            by_node[(run.workflow_id, t["node_id"], t["node_label"], mode_id, mode_label)] += 1
            by_project[(project, mode_id)] += 1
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
        byProject=[
            ProjectModeCount(projectId=p, modeId=m, count=c)
            for (p, m), c in by_project.most_common()
        ],
    )
