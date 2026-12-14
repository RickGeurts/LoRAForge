import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, status
from sqlmodel import Session, select

from app.db import get_session
from app.models.failure_ontology import FailureOntologyTable
from app.services import failure_layers
from app.models.workflow import Workflow, WorkflowTable
from app.routers.projects import require_project

router = APIRouter(prefix="/workflows", tags=["workflows"])


def _check_failure_bindings(workflow: Workflow, session: Session) -> None:
    """A node may only point at an ontology (and branches of it) that exist.

    A dangling binding would surface at review time as a step the analyst
    can't tag, which is the moment the vocabulary matters most.
    """
    for node in workflow.nodes:
        if node.failure_ontology_id is None:
            if node.failure_mode_scope:
                raise HTTPException(
                    status_code=422,
                    detail=f"Node {node.label!r} has a failure-mode scope but no failure ontology.",
                )
            continue
        row = session.get(FailureOntologyTable, node.failure_ontology_id)
        if row is None:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"Node {node.label!r} is bound to failure ontology "
                    f"{node.failure_ontology_id!r}, which does not exist."
                ),
            )
        if row.project_id is not None and row.project_id != workflow.project_id:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"Node {node.label!r} is bound to failure ontology "
                    f"{row.name!r}, which belongs to another project. Bind one "
                    "from this workflow's project or a shared one."
                ),
            )
        # A project layer's node may scope to generic branches too.
        known = {m.id for m in failure_layers.resolve(session, row).all_modes()}
        missing = [m for m in node.failure_mode_scope if m not in known]
        if missing:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"Node {node.label!r} scopes failure modes {missing} that "
                    f"are not in ontology {row.name!r}."
                ),
            )


@router.get("", response_model=list[Workflow], response_model_by_alias=True)
def list_workflows(
    project: str | None = None, session: Session = Depends(get_session)
) -> list[Workflow]:
    query = select(WorkflowTable)
    if project is not None:
        query = query.where(WorkflowTable.project_id == project)
    rows = session.exec(query).all()
    return [row.to_api() for row in rows]


@router.get("/{workflow_id}", response_model=Workflow, response_model_by_alias=True)
def get_workflow(
    workflow_id: str, session: Session = Depends(get_session)
) -> Workflow:
    row = session.get(WorkflowTable, workflow_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Workflow not found")
    return row.to_api()


@router.post(
    "/blank",
    response_model=Workflow,
    response_model_by_alias=True,
    status_code=status.HTTP_201_CREATED,
)
def create_blank_workflow(
    name: str | None = None,
    project: str | None = None,
    session: Session = Depends(get_session),
) -> Workflow:
    require_project(session, project)
    now = datetime.now(timezone.utc)
    workflow = Workflow(
        id=f"wf_{uuid.uuid4().hex[:12]}",
        name=(name or "").strip() or "Untitled workflow",
        version="0.1.0",
        description=None,
        projectId=project,
        nodes=[],
        edges=[],
        createdAt=now,
        updatedAt=now,
    )
    row = WorkflowTable.from_api(workflow)
    session.add(row)
    session.commit()
    session.refresh(row)
    return row.to_api()


@router.post(
    "",
    response_model=Workflow,
    response_model_by_alias=True,
    status_code=status.HTTP_201_CREATED,
)
def create_workflow(
    payload: Workflow, session: Session = Depends(get_session)
) -> Workflow:
    if session.get(WorkflowTable, payload.id) is not None:
        raise HTTPException(
            status_code=409, detail=f"Workflow {payload.id} already exists"
        )
    require_project(session, payload.project_id)
    _check_failure_bindings(payload, session)
    row = WorkflowTable.from_api(payload)
    session.add(row)
    session.commit()
    session.refresh(row)
    return row.to_api()


@router.put(
    "/{workflow_id}",
    response_model=Workflow,
    response_model_by_alias=True,
)
def replace_workflow(
    workflow_id: str,
    payload: Workflow,
    session: Session = Depends(get_session),
) -> Workflow:
    if workflow_id != payload.id:
        raise HTTPException(status_code=400, detail="Workflow ID mismatch")
    existing = session.get(WorkflowTable, workflow_id)
    if existing is None:
        raise HTTPException(status_code=404, detail="Workflow not found")
    # Saving the graph never moves the workflow: an editor that doesn't
    # know about projects would otherwise drop it out of its project.
    # Moves go through POST /projects/move, which checks the bindings.
    payload.project_id = existing.project_id
    _check_failure_bindings(payload, session)
    payload.updated_at = datetime.now(timezone.utc)
    session.delete(existing)
    session.flush()
    new_row = WorkflowTable.from_api(payload)
    session.add(new_row)
    session.commit()
    session.refresh(new_row)
    return new_row.to_api()


@router.delete("/{workflow_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_workflow(
    workflow_id: str, session: Session = Depends(get_session)
) -> None:
    row = session.get(WorkflowTable, workflow_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Workflow not found")
    session.delete(row)
    session.commit()
