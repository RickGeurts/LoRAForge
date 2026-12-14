import re
import uuid
from datetime import datetime, timezone
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel
from pydantic import Field as PydanticField
from sqlmodel import Session, select

from app.db import get_session
from app.models.task import Task, TaskKind, TaskTable, TaskVersion, UnmatchedAnswer
from app.models.workflow import NodeGroup
from app.services import ledger, ollama_client, task_contract, task_usage, task_versions

router = APIRouter(prefix="/tasks", tags=["tasks"])

_SLUG_RE = re.compile(r"^[a-z][a-z0-9_]*$")


class TaskFields(BaseModel):
    """The editable working copy. Governed fields (see task_contract) only
    take effect for runs and adapters once published as a version."""

    name: str
    description: str
    prompt_template: str = PydanticField(default="", alias="promptTemplate")
    expected_output: str = PydanticField(default="", alias="expectedOutput")
    node_group: NodeGroup = PydanticField(default="ai", alias="nodeGroup")
    default_base_model: str = PydanticField(
        default="llama3.1:8b", alias="defaultBaseModel"
    )
    kind: TaskKind = "generator"
    labels: list[str] = PydanticField(default_factory=list)
    label_definitions: dict[str, str] = PydanticField(
        default_factory=dict, alias="labelDefinitions"
    )
    label_aliases: dict[str, list[str]] = PydanticField(
        default_factory=dict, alias="labelAliases"
    )
    positive_label: str | None = PydanticField(default=None, alias="positiveLabel")
    unmatched_answer: UnmatchedAnswer = PydanticField(
        default="review", alias="unmatchedAnswer"
    )

    model_config = {"populate_by_name": True}


class TaskCreate(TaskFields):
    """Client payload for creating a task. Server fills builtin=False and timestamps."""

    id: str | None = None


class TaskUpdate(TaskFields):
    """Replace-style update of the working copy. ID and builtin can't change."""


class PublishRequest(BaseModel):
    actor: str
    note: str = ""


class ArchiveRequest(BaseModel):
    actor: str
    reason: str = ""


class TryRequest(BaseModel):
    text: str
    # Try the working copy (default) or a published version.
    version: int | None = None
    model: str | None = None


def _slugify(name: str) -> str:
    cleaned = re.sub(r"[^a-z0-9_]+", "_", name.lower()).strip("_")
    return cleaned or f"task_{uuid.uuid4().hex[:8]}"


def _ensure_valid_id(task_id: str) -> None:
    if not _SLUG_RE.match(task_id):
        raise HTTPException(
            status_code=400,
            detail="Task id must match ^[a-z][a-z0-9_]*$ (lowercase, digits, underscores).",
        )


def _row(session: Session, task_id: str) -> TaskTable:
    row = session.get(TaskTable, task_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Task not found")
    return row


def _apply_fields(row: TaskTable, payload: TaskFields) -> None:
    labels = task_contract.clean_labels(payload.labels) if payload.kind == "classifier" else []
    row.name = payload.name
    row.description = payload.description
    row.prompt_template = payload.prompt_template
    row.expected_output = payload.expected_output
    row.node_group = payload.node_group
    row.default_base_model = payload.default_base_model
    row.kind = payload.kind
    row.labels = labels
    row.label_definitions = {
        k: v for k, v in (payload.label_definitions or {}).items() if k in labels and v.strip()
    }
    row.label_aliases = {
        k: task_contract.clean_labels(v)
        for k, v in (payload.label_aliases or {}).items()
        if k in labels and task_contract.clean_labels(v)
    }
    row.positive_label = payload.positive_label if payload.positive_label in labels else None
    row.unmatched_answer = payload.unmatched_answer
    row.updated_at = datetime.now(timezone.utc)


@router.get("", response_model=list[Task], response_model_by_alias=True)
def list_tasks(
    group: Literal["documents", "ai", "rules", "logic", "output"] | None = Query(
        default=None,
        description="Filter to one nodeGroup (e.g. ai for the workflow editor palette).",
    ),
    include_archived: bool = Query(default=True, alias="includeArchived"),
    session: Session = Depends(get_session),
) -> list[Task]:
    stmt = select(TaskTable)
    if group is not None:
        stmt = stmt.where(TaskTable.node_group == group)
    rows = session.exec(stmt).all()
    return [
        task_versions.describe(session, row)
        for row in rows
        if include_archived or row.archived_at is None
    ]


@router.get("/usage")
def all_usage(session: Session = Depends(get_session)) -> dict[str, dict[str, int]]:
    """Counts of what uses each task, for the tasks list."""
    full = task_usage.usage(session)
    ids = [r.id for r in session.exec(select(TaskTable)).all()]
    return {tid: task_usage.counts(full.get(tid)) for tid in ids}


@router.get("/fields")
def prompt_fields() -> dict[str, list[str]]:
    """Prompt values a task can use: filled by the task itself or by a run."""
    return {
        "task": list(task_contract.TASK_PROVIDED_FIELDS),
        "run": list(task_contract.RUN_PROVIDED_FIELDS),
    }


@router.get("/{task_id}", response_model=Task, response_model_by_alias=True)
def get_task(task_id: str, session: Session = Depends(get_session)) -> Task:
    return task_versions.describe(session, _row(session, task_id))


@router.post(
    "",
    response_model=Task,
    response_model_by_alias=True,
    status_code=status.HTTP_201_CREATED,
)
def create_task(
    payload: TaskCreate, session: Session = Depends(get_session)
) -> Task:
    task_id = (payload.id or _slugify(payload.name)).strip().lower()
    _ensure_valid_id(task_id)
    if session.get(TaskTable, task_id) is not None:
        raise HTTPException(
            status_code=409, detail=f"Task {task_id!r} already exists."
        )
    now = datetime.now(timezone.utc)
    row = TaskTable(
        id=task_id,
        name=payload.name,
        description=payload.description,
        node_group=payload.node_group,
        builtin=False,
        created_at=now,
        updated_at=now,
    )
    _apply_fields(row, payload)
    session.add(row)
    session.commit()
    session.refresh(row)
    return task_versions.describe(session, row)


@router.put(
    "/{task_id}", response_model=Task, response_model_by_alias=True
)
def replace_task(
    task_id: str,
    payload: TaskUpdate,
    session: Session = Depends(get_session),
) -> Task:
    row = _row(session, task_id)
    if row.archived_at is not None:
        raise HTTPException(status_code=409, detail="This task is archived. Restore it before editing.")
    _apply_fields(row, payload)
    session.add(row)
    session.commit()
    session.refresh(row)
    return task_versions.describe(session, row)


@router.delete("/{task_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_task(task_id: str, session: Session = Depends(get_session)) -> None:
    row = _row(session, task_id)
    if row.builtin:
        raise HTTPException(
            status_code=409,
            detail="Built-in tasks can't be deleted. Archive it instead.",
        )
    entry = task_usage.usage(session, [task_id]).get(task_id)
    if task_usage.in_use(entry):
        c = task_usage.counts(entry)
        raise HTTPException(
            status_code=409,
            detail=(
                f"Task {task_id!r} is in use ({c['adapters']} adapters, "
                f"{c['datasetVersions']} datasets, {c['workflowNodes']} workflow "
                f"nodes, {c['runs']} runs). Deleting it would break their "
                "records; archive it instead."
            ),
        )
    for v in task_versions.versions_of(session, task_id):
        session.delete(v)
    session.delete(row)
    session.commit()


# ── Versions ─────────────────────────────────────────────────────────────


@router.get("/{task_id}/versions", response_model=list[TaskVersion], response_model_by_alias=True)
def list_versions(task_id: str, session: Session = Depends(get_session)) -> list[TaskVersion]:
    _row(session, task_id)
    return [v.to_api() for v in reversed(task_versions.versions_of(session, task_id))]


@router.get("/{task_id}/versions/{version}", response_model=TaskVersion, response_model_by_alias=True)
def get_version(task_id: str, version: int, session: Session = Depends(get_session)) -> TaskVersion:
    v = task_versions.get_version(session, task_id, version)
    if v is None:
        raise HTTPException(status_code=404, detail=f"Task {task_id!r} has no v{version}.")
    return v.to_api()


@router.get("/{task_id}/draft")
def draft_changes(task_id: str, session: Session = Depends(get_session)) -> dict[str, Any]:
    """How the working copy differs from the latest published version, and
    whether it can be published."""
    row = _row(session, task_id)
    task = row.to_api()
    head = task_versions.latest(session, task_id)
    content = task_contract.governed_content(task)
    return {
        "baseVersion": head.version if head else None,
        "changes": task_contract.diff(head.content if head else None, content),
        "contentHash": task_contract.content_hash(content),
        "problems": task_versions.publish_problems(task),
    }


@router.post("/{task_id}/publish", response_model=TaskVersion, response_model_by_alias=True)
def publish(
    task_id: str, payload: PublishRequest, session: Session = Depends(get_session)
) -> TaskVersion:
    try:
        version = task_versions.publish(session, task_id, actor=payload.actor, note=payload.note)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except task_versions.TaskVersionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    session.commit()
    session.refresh(version)
    return version.to_api()


# ── Archive ──────────────────────────────────────────────────────────────


def _archive_subject_hash(session: Session, task_id: str) -> str:
    head = task_versions.latest(session, task_id)
    return head.content_hash if head else task_contract.task_hash(_row(session, task_id).to_api())


@router.post("/{task_id}/archive", response_model=Task, response_model_by_alias=True)
def archive(task_id: str, payload: ArchiveRequest, session: Session = Depends(get_session)) -> Task:
    row = _row(session, task_id)
    actor = payload.actor.strip()
    if not actor:
        raise HTTPException(status_code=422, detail="Say who is archiving this task.")
    if row.archived_at is not None:
        raise HTTPException(status_code=409, detail="This task is already archived.")
    row.archived_at = datetime.now(timezone.utc)
    row.archived_by = actor
    row.archive_reason = payload.reason.strip() or None
    session.add(row)
    ledger.append(
        session,
        event="task.archived",
        subject_id=task_id,
        subject_hash=_archive_subject_hash(session, task_id),
        actor=actor,
        note=f"{task_id} archived" + (f": {payload.reason.strip()}" if payload.reason.strip() else ""),
    )
    session.commit()
    session.refresh(row)
    return task_versions.describe(session, row)


@router.post("/{task_id}/restore", response_model=Task, response_model_by_alias=True)
def restore(task_id: str, payload: ArchiveRequest, session: Session = Depends(get_session)) -> Task:
    row = _row(session, task_id)
    actor = payload.actor.strip()
    if not actor:
        raise HTTPException(status_code=422, detail="Say who is restoring this task.")
    if row.archived_at is None:
        raise HTTPException(status_code=409, detail="This task is not archived.")
    row.archived_at = None
    row.archived_by = None
    row.archive_reason = None
    session.add(row)
    ledger.append(
        session,
        event="task.restored",
        subject_id=task_id,
        subject_hash=_archive_subject_hash(session, task_id),
        actor=actor,
        note=f"{task_id} restored" + (f": {payload.reason.strip()}" if payload.reason.strip() else ""),
    )
    session.commit()
    session.refresh(row)
    return task_versions.describe(session, row)


# ── Usage and trying a prompt ────────────────────────────────────────────


@router.get("/{task_id}/usage")
def usage(task_id: str, session: Session = Depends(get_session)) -> dict[str, Any]:
    _row(session, task_id)
    entry = task_usage.usage(session, [task_id]).get(task_id) or {
        "adapters": [], "datasetVersions": [], "datasets": [], "workflowNodes": [], "runs": 0, "runsByVersion": {},
    }
    return {**entry, "counts": task_usage.counts(entry), "canDelete": not task_usage.in_use(entry)}


@router.post("/{task_id}/try")
def try_prompt(task_id: str, payload: TryRequest, session: Session = Depends(get_session)) -> dict[str, Any]:
    """Render the prompt on a piece of text and ask Ollama once.

    A try is not a run: nothing is recorded and nothing enters the ledger.
    When Ollama is down this says so instead of returning placeholder text.
    """
    row = _row(session, task_id)
    if payload.version is not None:
        task = task_versions.at_version(session, task_id, payload.version)
        if task is None:
            raise HTTPException(status_code=404, detail=f"Task {task_id!r} has no v{payload.version}.")
    else:
        task = task_versions.describe(session, row)
    if not task.prompt_template.strip():
        raise HTTPException(status_code=422, detail="This task has no prompt template to try.")
    text = payload.text
    values = {"document_text": text, "clauses": text, "document": "the input document", **task_contract.prompt_values(task)}
    fields = task_contract.template_fields(task.prompt_template)
    missing = [f for f in fields if f not in values]

    class _Inputs(dict):
        def __missing__(self, key: str) -> str:
            return ""

    prompt = task.prompt_template.format_map(_Inputs(values))
    result = ollama_client.generate(prompt, model=payload.model or task.default_base_model)
    if result.stub:
        raise HTTPException(
            status_code=503,
            detail="Ollama is not reachable, so the prompt could not be tried. Nothing was recorded.",
        )
    matched = task_contract.match_label(task, result.response) if task.kind == "classifier" else None
    return {
        "prompt": prompt,
        "promptChars": len(prompt),
        "emptyFields": missing,
        "answer": result.response,
        "model": result.model,
        "latencyMs": result.latency_ms,
        "matched": matched,
        "version": task.version,
    }
