"""What uses a task: adapters, dataset versions, workflow nodes and runs.

Read-only. Drives the "Used by" tab, the list's counts, and the rule that
only a task nothing uses may be deleted.
"""
from __future__ import annotations

from typing import Any

from sqlmodel import Session, select

from app.models.adapter import AdapterTable
from app.models.dataset import DatasetTable
from app.models.dataset_version import DatasetVersionTable
from app.models.run import RunTable
from app.models.workflow import WorkflowTable

# Generic AI node types bind a task through config.task_id; every other
# node type is bound to the task whose id is its type.
_GENERIC_AI_TYPES = {"classifier", "generator"}


def _node_task(node: dict[str, Any]) -> str | None:
    config = node.get("config") or {}
    if node.get("type") in _GENERIC_AI_TYPES:
        tid = config.get("task_id")
        return tid if isinstance(tid, str) and tid else None
    return node.get("type")


def _pinned(node: dict[str, Any]) -> int | None:
    raw = (node.get("config") or {}).get("task_version")
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw
    if isinstance(raw, str) and raw.strip().isdigit():
        return int(raw)
    return None


def _entry_get(entry: dict[str, Any], camel: str, snake: str) -> Any:
    return entry.get(camel, entry.get(snake))


def usage(session: Session, task_ids: list[str] | None = None) -> dict[str, dict[str, Any]]:
    """Per task id: the things that use it, with the version each pins."""
    wanted = set(task_ids) if task_ids is not None else None
    out: dict[str, dict[str, Any]] = {}

    def bucket(tid: str) -> dict[str, Any]:
        return out.setdefault(
            tid,
            {"adapters": [], "datasetVersions": [], "datasets": [], "workflowNodes": [], "runs": 0, "runsByVersion": {}},
        )

    def keep(tid: str | None) -> bool:
        return bool(tid) and (wanted is None or tid in wanted)

    for a in session.exec(select(AdapterTable)).all():
        if keep(a.task_type):
            bucket(a.task_type)["adapters"].append(
                {"id": a.id, "name": a.name, "version": a.version, "status": a.status, "taskVersion": a.task_version}
            )

    datasets = {d.id: d for d in session.exec(select(DatasetTable)).all()}
    versioned: set[str] = set()
    for v in session.exec(select(DatasetVersionTable)).all():
        labels = v.labels or {}
        ds = datasets.get(v.dataset_id)
        tid = labels.get("taskId") or (ds.task_type if ds else None)
        versioned.add(v.dataset_id)
        if keep(tid):
            bucket(tid)["datasetVersions"].append(
                {
                    "id": v.id,
                    "datasetId": v.dataset_id,
                    "datasetName": ds.name if ds else v.dataset_id,
                    "version": v.version,
                    "status": v.status,
                    "taskVersion": labels.get("taskVersion"),
                }
            )
    for d in datasets.values():
        if d.id not in versioned and keep(d.task_type):
            bucket(d.task_type)["datasets"].append({"id": d.id, "name": d.name})

    for w in session.exec(select(WorkflowTable)).all():
        for node in w.nodes or []:
            if node.get("group") != "ai":
                continue
            tid = _node_task(node)
            if keep(tid):
                bucket(tid)["workflowNodes"].append(
                    {
                        "workflowId": w.id,
                        "workflowName": w.name,
                        "projectId": w.project_id,
                        "nodeId": node.get("id"),
                        "nodeLabel": node.get("label"),
                        "taskVersion": _pinned(node),
                        "adapterId": node.get("adapter_id") or node.get("adapterId"),
                    }
                )

    for run in session.exec(select(RunTable)).all():
        seen: set[str] = set()
        for entry in run.trace or []:
            tid = _entry_get(entry, "taskId", "task_id")
            if not keep(tid):
                continue
            b = bucket(tid)
            evidence = entry.get("evidence") or {}
            version = (evidence.get("task") or {}).get("version")
            key = f"v{version}" if version is not None else "before versions"
            if tid not in seen:
                b["runs"] += 1
                b["runsByVersion"][key] = b["runsByVersion"].get(key, 0) + 1
                seen.add(tid)
    return out


def counts(entry: dict[str, Any] | None) -> dict[str, int]:
    entry = entry or {}
    return {
        "adapters": len(entry.get("adapters") or []),
        "datasetVersions": len(entry.get("datasetVersions") or []) + len(entry.get("datasets") or []),
        "workflowNodes": len(entry.get("workflowNodes") or []),
        "runs": int(entry.get("runs") or 0),
    }


def in_use(entry: dict[str, Any] | None) -> bool:
    return any(counts(entry).values())
