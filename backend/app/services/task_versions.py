"""Task versions: storing, reading, publishing and pinning them.

The task row is the working copy anyone can edit. Publishing freezes its
governed content (task_contract.governed_content) as version N with a
content hash, who published it and why, and enters it in the ledger. A
published version never changes. Adapters, dataset versions, workflow
nodes and runs point at a version, so an edit made later never changes
what an existing adapter was trained for or what a run was asked.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlmodel import Session, select

from app.models.task import Task, TaskTable, TaskVersion, TaskVersionTable
from app.services import ledger, task_contract


class TaskVersionError(ValueError):
    pass


def _now() -> datetime:
    return datetime.now(timezone.utc)


def versions_of(session: Session, task_id: str) -> list[TaskVersionTable]:
    return list(
        session.exec(
            select(TaskVersionTable)
            .where(TaskVersionTable.task_id == task_id)
            .order_by(TaskVersionTable.version)  # type: ignore[arg-type]
        ).all()
    )


def get_version(session: Session, task_id: str, version: int) -> TaskVersionTable | None:
    return session.get(TaskVersionTable, f"{task_id}@{version}")


def latest(session: Session, task_id: str) -> TaskVersionTable | None:
    versions = versions_of(session, task_id)
    return versions[-1] if versions else None


def describe(session: Session, row: TaskTable) -> Task:
    """The working copy, with its version standing filled in."""
    task = row.to_api()
    digest = task_contract.task_hash(task)
    head = latest(session, row.id)
    task.content_hash = digest
    task.published_version = head.version if head else None
    if head is not None and head.content_hash == digest:
        task.version = head.version
        task.draft = False
    else:
        task.version = None
        task.draft = True
    return task


def at_version(session: Session, task_id: str, version: int) -> Task | None:
    """The task as published in `version`: its frozen governed content on
    top of the live name and description."""
    row = session.get(TaskTable, task_id)
    v = get_version(session, task_id, version)
    if row is None or v is None:
        return None
    task = task_contract.apply_content(describe(session, row), v.content)
    task.version = v.version
    task.content_hash = v.content_hash
    task.draft = False
    return task


def published(session: Session, task_id: str | None) -> Task | None:
    """The latest published version, or the working copy (version None)
    for a task that has never been published."""
    if not task_id:
        return None
    row = session.get(TaskTable, task_id)
    if row is None:
        return None
    head = latest(session, task_id)
    if head is None:
        return describe(session, row)
    return at_version(session, task_id, head.version)


def registry(session: Session) -> dict[str, Task]:
    """Every task for the executor: `<id>` is its latest published version
    (or the working copy when never published) and `<id>@<n>` each
    published version, for nodes that pin one."""
    out: dict[str, Task] = {}
    rows = {r.id: r for r in session.exec(select(TaskTable)).all()}
    described = {tid: describe(session, r) for tid, r in rows.items()}
    by_task: dict[str, list[TaskVersionTable]] = {}
    for v in session.exec(select(TaskVersionTable)).all():
        by_task.setdefault(v.task_id, []).append(v)
    for tid, base in described.items():
        versions = sorted(by_task.get(tid, []), key=lambda v: v.version)
        for v in versions:
            t = task_contract.apply_content(base, v.content)
            t.version, t.content_hash, t.draft = v.version, v.content_hash, False
            out[f"{tid}@{v.version}"] = t
        out[tid] = out[f"{tid}@{versions[-1].version}"] if versions else base
    return out


def publish(
    session: Session, task_id: str, *, actor: str, note: str = ""
) -> TaskVersionTable:
    """Freeze the working copy as the next version. The caller commits."""
    actor = (actor or "").strip()
    if not actor:
        raise TaskVersionError("Say who is publishing this version.")
    row = session.get(TaskTable, task_id)
    if row is None:
        raise LookupError(f"Task {task_id!r} not found")
    if row.archived_at is not None:
        raise TaskVersionError("This task is archived. Restore it before publishing.")
    task = row.to_api()
    problems = publish_problems(task)
    if problems:
        raise TaskVersionError("Can't publish: " + " ".join(problems))
    content = task_contract.governed_content(task)
    digest = task_contract.content_hash(content)
    head = latest(session, task_id)
    if head is not None and head.content_hash == digest:
        raise TaskVersionError(
            f"Nothing to publish: the working copy is the same as v{head.version}."
        )
    number = (head.version + 1) if head else 1
    version = TaskVersionTable(
        id=f"{task_id}@{number}",
        task_id=task_id,
        version=number,
        name=row.name,
        description=row.description,
        content=content,
        content_hash=digest,
        published_at=_now(),
        published_by=actor,
        note=note.strip(),
    )
    session.add(version)
    session.flush()
    ledger.append(
        session,
        event="task.published",
        subject_id=version.id,
        subject_hash=digest,
        actor=actor,
        note=f"{task_id} v{number} published" + (f": {note.strip()}" if note.strip() else ""),
    )
    return version


def publish_problems(task: Task) -> list[str]:
    problems: list[str] = []
    if task.kind == "classifier":
        labels = task_contract.clean_labels(task.labels)
        if len(labels) < 2:
            problems.append("A classifier needs at least two labels.")
        if task.positive_label and task.positive_label not in labels:
            problems.append(f"Positive label {task.positive_label!r} is not one of the labels.")
        seen: dict[str, str] = {}
        for label in labels:
            for s in [label, *task_contract.clean_labels((task.label_aliases or {}).get(label))]:
                key = task_contract._norm(s)
                if key in seen and seen[key] != label:
                    problems.append(f"{s!r} is used for both {seen[key]!r} and {label!r}.")
                seen[key] = label
    return problems


def backfill(session: Session) -> int:
    """Publish each task that has no version yet as its v1, as it stands.

    The ledger entry is `task.backfilled`: it vouches for the content from
    now on and says nothing about edits before versions existed.
    """
    count = 0
    for row in session.exec(select(TaskTable)).all():
        if latest(session, row.id) is not None:
            continue
        content = task_contract.governed_content(row.to_api())
        digest = task_contract.content_hash(content)
        version = TaskVersionTable(
            id=f"{row.id}@1",
            task_id=row.id,
            version=1,
            name=row.name,
            description=row.description,
            content=content,
            content_hash=digest,
            published_at=_now(),
            published_by="system",
            note="Task as it stood when task versions were introduced.",
        )
        session.add(version)
        session.flush()
        ledger.append(
            session,
            event="task.backfilled",
            subject_id=version.id,
            subject_hash=digest,
            actor="system",
            note=f"{row.id} v1: existing task frozen when versions were introduced",
        )
        count += 1
    if count:
        session.commit()
    return count


def to_api(row: TaskVersionTable) -> TaskVersion:
    return row.to_api()


def summary(row: TaskVersionTable) -> dict[str, Any]:
    return {
        "taskId": row.task_id,
        "version": row.version,
        "contentHash": row.content_hash,
    }
