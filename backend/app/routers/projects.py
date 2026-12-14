import re
import uuid
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from pydantic import Field as PydanticField
from sqlmodel import Session, select

from app.db import get_session
from app.models.dataset import DatasetTable
from app.models.failure_ontology import FailureOntologyTable
from app.models.project import Project, ProjectTable, ProjectWrite
from app.models.run import RunTable
from app.models.workflow import WorkflowTable

router = APIRouter(prefix="/projects", tags=["projects"])

_ID_RE = re.compile(r"^[a-z][a-z0-9_-]*$")


def _slugify(name: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    if not cleaned or not cleaned[0].isalpha():
        cleaned = f"p-{cleaned}" if cleaned else f"p-{uuid.uuid4().hex[:8]}"
    return cleaned


def require_project(session: Session, project_id: str | None) -> None:
    """422 unless `project_id` is None (unassigned) or names a project."""
    if project_id is not None and session.get(ProjectTable, project_id) is None:
        raise HTTPException(
            status_code=422, detail=f"Project {project_id!r} does not exist."
        )


def run_in_project(run: RunTable, project_id: str, workflow_projects: dict[str, str | None]) -> bool:
    """Whether a run belongs to a project.

    Runs recorded since projects existed carry their project frozen in.
    Older runs don't, and stamping one now would change its record hash;
    those are attributed through their workflow's current project.
    """
    if run.project_id is not None:
        return run.project_id == project_id
    return workflow_projects.get(run.workflow_id) == project_id


class ProjectCounts(BaseModel):
    workflows: int
    failure_ontologies: int = PydanticField(alias="failureOntologies")
    datasets: int
    runs: int

    model_config = {"populate_by_name": True}


class ProjectSummary(Project):
    counts: ProjectCounts


def _counts(session: Session) -> dict[str, ProjectCounts]:
    workflows = session.exec(select(WorkflowTable)).all()
    wf_project = {w.id: w.project_id for w in workflows}
    tallies: dict[str, dict[str, int]] = {}

    def bump(pid: str | None, key: str) -> None:
        if pid is None:
            return
        t = tallies.setdefault(
            pid, {"workflows": 0, "failureOntologies": 0, "datasets": 0, "runs": 0}
        )
        t[key] += 1

    for w in workflows:
        bump(w.project_id, "workflows")
    for o in session.exec(select(FailureOntologyTable)).all():
        bump(o.project_id, "failureOntologies")
    for d in session.exec(select(DatasetTable)).all():
        bump(d.project_id, "datasets")
    for r in session.exec(select(RunTable)).all():
        bump(r.project_id or wf_project.get(r.workflow_id), "runs")
    return {pid: ProjectCounts(**t) for pid, t in tallies.items()}


def _summary(project: Project, counts: dict[str, ProjectCounts]) -> ProjectSummary:
    return ProjectSummary(
        **project.model_dump(by_alias=True),
        counts=counts.get(project.id)
        or ProjectCounts(workflows=0, failureOntologies=0, datasets=0, runs=0),
    )


@router.get("", response_model=list[ProjectSummary], response_model_by_alias=True)
def list_projects(session: Session = Depends(get_session)) -> list[ProjectSummary]:
    counts = _counts(session)
    rows = session.exec(select(ProjectTable)).all()
    projects = sorted((r.to_api() for r in rows), key=lambda p: p.name.lower())
    return [_summary(p, counts) for p in projects]


@router.get("/{project_id}", response_model=ProjectSummary, response_model_by_alias=True)
def get_project(project_id: str, session: Session = Depends(get_session)) -> ProjectSummary:
    row = session.get(ProjectTable, project_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Project not found")
    return _summary(row.to_api(), _counts(session))


@router.post(
    "",
    response_model=Project,
    response_model_by_alias=True,
    status_code=status.HTTP_201_CREATED,
)
def create_project(payload: ProjectWrite, session: Session = Depends(get_session)) -> Project:
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="A project needs a name.")
    project_id = (payload.id or _slugify(name)).strip().lower()
    if not _ID_RE.match(project_id):
        raise HTTPException(
            status_code=422, detail="Project id must match ^[a-z][a-z0-9_-]*$."
        )
    if session.get(ProjectTable, project_id) is not None:
        raise HTTPException(
            status_code=409, detail=f"Project {project_id!r} already exists."
        )
    now = datetime.now(timezone.utc)
    row = ProjectTable.from_api(
        Project(
            id=project_id,
            name=name,
            description=payload.description.strip(),
            context=payload.context.strip(),
            createdAt=now,
            updatedAt=now,
        )
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    return row.to_api()


@router.put("/{project_id}", response_model=Project, response_model_by_alias=True)
def update_project(
    project_id: str, payload: ProjectWrite, session: Session = Depends(get_session)
) -> Project:
    row = session.get(ProjectTable, project_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Project not found")
    if payload.id is not None and payload.id != project_id:
        raise HTTPException(status_code=400, detail="Project id mismatch")
    if not payload.name.strip():
        raise HTTPException(status_code=422, detail="A project needs a name.")
    row.name = payload.name.strip()
    row.description = payload.description.strip()
    row.context = payload.context.strip()
    row.updated_at = datetime.now(timezone.utc)
    session.add(row)
    session.commit()
    session.refresh(row)
    return row.to_api()


@router.delete("/{project_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_project(project_id: str, session: Session = Depends(get_session)) -> None:
    row = session.get(ProjectTable, project_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Project not found")
    counts = _counts(session).get(project_id)
    if counts is not None and (
        counts.workflows or counts.failure_ontologies or counts.datasets or counts.runs
    ):
        # Runs are audit records: deleting their project would leave them
        # citing a workstream that no longer exists. Empty it first.
        raise HTTPException(
            status_code=409,
            detail=(
                f"Project still holds {counts.workflows} workflow(s), "
                f"{counts.failure_ontologies} failure ontolog(ies), "
                f"{counts.datasets} dataset(s) and {counts.runs} run(s). "
                "Move or delete them first."
            ),
        )
    session.delete(row)
    session.commit()


ItemKind = Literal["workflow", "failure_ontology", "dataset"]


class MoveRequest(BaseModel):
    """Assign one item to a project, or (projectId null) to none.

    For a failure ontology, no project means shared across projects.
    """

    kind: ItemKind
    id: str
    project_id: str | None = PydanticField(default=None, alias="projectId")

    model_config = {"populate_by_name": True}


@router.post("/move", status_code=status.HTTP_204_NO_CONTENT)
def move_item(payload: MoveRequest, session: Session = Depends(get_session)) -> None:
    target = payload.project_id
    require_project(session, target)

    if payload.kind == "dataset":
        ds = session.get(DatasetTable, payload.id)
        if ds is None:
            raise HTTPException(status_code=404, detail="Dataset not found")
        ds.project_id = target
        session.add(ds)

    elif payload.kind == "workflow":
        wf = session.get(WorkflowTable, payload.id)
        if wf is None:
            raise HTTPException(status_code=404, detail="Workflow not found")
        # A workflow can't take a project-owned vocabulary into another
        # project: rebind those nodes (or share the ontology) first.
        for node in wf.to_api().nodes:
            if node.failure_ontology_id is None:
                continue
            onto = session.get(FailureOntologyTable, node.failure_ontology_id)
            if onto is not None and onto.project_id is not None and onto.project_id != target:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"Node {node.label!r} is bound to failure ontology "
                        f"{onto.name!r}, which belongs to another project. "
                        "Rebind the node or make the ontology shared first."
                    ),
                )
        wf.project_id = target
        session.add(wf)
        # Runs already recorded keep the project they were frozen with.

    else:
        onto = session.get(FailureOntologyTable, payload.id)
        if onto is None:
            raise HTTPException(status_code=404, detail="Failure ontology not found")
        if target is not None:
            layers = [
                r.name
                for r in session.exec(
                    select(FailureOntologyTable).where(
                        FailureOntologyTable.extends_id == onto.id
                    )
                ).all()
            ]
            if layers:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        "Project layers are built on this generic layer "
                        f"({', '.join(layers)}); it has to stay shared."
                    ),
                )
            users = [
                f"{wf.name} / {node.label}"
                for wf in session.exec(select(WorkflowTable)).all()
                if wf.project_id != target
                for node in wf.to_api().nodes
                if node.failure_ontology_id == onto.id
            ]
            if users:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        "Workflows in other projects still bind this ontology: "
                        f"{', '.join(users)}. Unbind them first, or keep it shared."
                    ),
                )
        onto.project_id = target
        session.add(onto)

    session.commit()
