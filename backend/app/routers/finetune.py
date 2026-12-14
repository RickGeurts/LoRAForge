"""Fine-tune routes.

POST /finetune kicks off training in a background thread and returns the
queued FineTuneRun row immediately. The thread writes progress updates to
the same row while training runs, so the frontend can poll /finetune for
live status. Mock training stays synchronous because it's instant.
"""
import threading
import traceback
import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from sqlmodel import Session, select

from app.db import engine, get_session
from app.models.adapter import AdapterTable
from app.models.dataset import DatasetTable
from app.models.finetune import (
    FineTuneHyperparams,
    FineTuneRun,
    FineTuneRunCreate,
    FineTuneRunTable,
)
from app.services import task_versions
from app.services import dataset_versions as dv
from app.services.finetune_executor import execute_finetune
from app.services.real_finetune import (
    execute_real_finetune,
    is_supported_base,
)

router = APIRouter(prefix="/finetune", tags=["finetune"])


@router.get("", response_model=list[FineTuneRun], response_model_by_alias=True)
def list_finetune_runs(session: Session = Depends(get_session)) -> list[FineTuneRun]:
    rows = session.exec(select(FineTuneRunTable)).all()
    return [row.to_api() for row in rows]


@router.get("/{run_id}", response_model=FineTuneRun, response_model_by_alias=True)
def get_finetune_run(
    run_id: str, session: Session = Depends(get_session)
) -> FineTuneRun:
    row = session.get(FineTuneRunTable, run_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Fine-tune run not found")
    return row.to_api()


@router.post(
    "",
    response_model=FineTuneRun,
    response_model_by_alias=True,
    status_code=status.HTTP_201_CREATED,
)
def create_finetune_run(
    payload: FineTuneRunCreate, session: Session = Depends(get_session)
) -> FineTuneRun:
    dataset_row = session.get(DatasetTable, payload.dataset_id)
    if dataset_row is None:
        raise HTTPException(
            status_code=404, detail=f"Dataset {payload.dataset_id} not found"
        )
    # Resolve the version now, so the run names exactly what it trains on
    # from the moment it is queued, and a bad version fails the request
    # instead of the background thread.
    try:
        data = dv.resolve_training_data(
            session, payload.dataset_id, payload.dataset_version_id
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except dv.VersionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if data.version_id and not payload.dataset_version_id:
        payload = payload.model_copy(update={"dataset_version_id": data.version_id})

    run_id = f"ft_{uuid.uuid4().hex[:12]}"
    started = datetime.now(timezone.utc)
    placeholder = FineTuneRun(
        id=run_id,
        datasetId=payload.dataset_id,
        datasetVersionId=data.version_id,
        datasetVersion=data.version,
        datasetHash=data.content_hash,
        splitCounts=_split_counts(data.splits),
        baseModel=payload.base_model,
        adapterName=payload.adapter_name,
        taskType=dataset_row.task_type,
        hyperparams=payload.hyperparams,
        status="queued",
        metrics=None,
        producedAdapterId=None,
        trace=[],
        trainingPairs=[],
        progress=0.0,
        currentStep=0,
        totalSteps=0,
        currentEpoch=0,
        error=None,
        startedAt=started,
        finishedAt=None,
    )
    session.add(FineTuneRunTable.from_api(placeholder))
    session.commit()

    threading.Thread(
        target=_run_in_thread,
        args=(run_id, payload),
        daemon=True,
    ).start()

    return placeholder


@router.delete("/{run_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_finetune_run(
    run_id: str, session: Session = Depends(get_session)
) -> None:
    row = session.get(FineTuneRunTable, run_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Fine-tune run not found")
    # The run is the link from an adapter to the data it learned from.
    if row.produced_adapter_id and session.get(AdapterTable, row.produced_adapter_id):
        raise HTTPException(
            status_code=409,
            detail=(
                f"Fine-tune run {run_id} produced adapter {row.produced_adapter_id}; "
                "it stays as that adapter's training record."
            ),
        )
    session.delete(row)
    session.commit()


# ---- background-thread plumbing -------------------------------------------


def _split_counts(splits: dict[str, str] | None) -> dict[str, int] | None:
    if splits is None:
        return None
    counts = {"train": 0, "validation": 0, "test": 0}
    for part in splits.values():
        counts[part] = counts.get(part, 0) + 1
    return counts


def _update_run(run_id: str, **fields: Any) -> None:
    """Open a fresh session and patch the FineTuneRun row.

    Called from the training thread, so it must not share the request's
    session. Any unknown column name is silently ignored — keeps the
    on_progress callback flexible.
    """
    with Session(engine) as session:
        row = session.get(FineTuneRunTable, run_id)
        if row is None:
            return
        for key, value in fields.items():
            if hasattr(row, key):
                setattr(row, key, value)
        session.add(row)
        session.commit()


def _training_task(session: Session, task_id: str, version_id: str | None):
    """The task version a fine-tune trains for: the one the dataset version
    pinned, else the latest published version."""
    from app.models.dataset_version import DatasetVersionTable

    if version_id:
        version = session.get(DatasetVersionTable, version_id)
        pinned = (version.labels or {}).get("taskVersion") if version else None
        if isinstance(pinned, int):
            task = task_versions.at_version(session, task_id, pinned)
            if task is not None:
                return task
    return task_versions.published(session, task_id)


def _run_in_thread(run_id: str, payload: FineTuneRunCreate) -> None:
    try:
        _update_run(run_id, status="running")

        with Session(engine) as session:
            data = dv.resolve_training_data(
                session, payload.dataset_id, payload.dataset_version_id
            )
            dataset = data.dataset
            task = _training_task(session, dataset.task_type, data.version_id)

        on_progress = lambda fields: _update_run(run_id, **fields)  # noqa: E731

        if is_supported_base(payload.base_model):
            run, adapter = execute_real_finetune(
                dataset=dataset,
                base_model=payload.base_model,
                adapter_name=payload.adapter_name,
                hyperparams=payload.hyperparams,
                task=task,
                on_progress=on_progress,
                splits=data.splits,
            )
        else:
            run, adapter = execute_finetune(
                dataset=dataset,
                base_model=payload.base_model,
                adapter_name=payload.adapter_name,
                hyperparams=payload.hyperparams,
                task=task,
                splits=data.splits,
            )

        # Replace the placeholder row with the real one (preserving its id)
        # and persist the produced adapter. Carry forward the live step
        # counters from the placeholder so completed runs still show
        # "step N/N — epoch K/K" instead of zeros.
        run.id = run_id
        # The adapter is pinned to the task version it learned: a workflow
        # step that binds it must use the same version.
        if task is not None and task.version is not None:
            adapter.task_version = task.version
            adapter.task_hash = task.content_hash
        run.dataset_version_id = data.version_id
        run.dataset_version = data.version
        run.dataset_hash = data.content_hash
        run.split_counts = _split_counts(data.splits)
        run.progress = 1.0
        run.status = "completed"
        with Session(engine) as session:
            existing = session.get(FineTuneRunTable, run_id)
            if existing is not None:
                run.total_steps = max(run.total_steps, int(existing.total_steps or 0))
                run.current_step = max(run.current_step, int(existing.current_step or 0))
                run.current_epoch = max(
                    run.current_epoch, int(existing.current_epoch or 0)
                )
                session.delete(existing)
                session.flush()
            session.add(FineTuneRunTable.from_api(run))
            session.add(AdapterTable.from_api(adapter))
            session.commit()
    except Exception as exc:  # noqa: BLE001 — surface any failure on the row
        traceback.print_exc()
        _update_run(
            run_id,
            status="failed",
            error=str(exc),
            finished_at=datetime.now(timezone.utc),
        )
