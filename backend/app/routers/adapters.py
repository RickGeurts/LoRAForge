"""Adapter registry.

Adapters are governed artifacts. What an adapter *is* (base model, task,
weights and their hash, evaluation metrics) is fixed once it leaves draft;
only its display name stays editable. Its status moves only through
`POST /adapters/{id}/status`, and every move is a ledger entry naming who
made it and on what basis. A run uses only adapters whose status allows
it (see `executor._adapter_gate`).
"""
import shutil
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlmodel import Session, select

from app.db import get_session
from app.models.adapter import Adapter, AdapterStatus, AdapterTable
from app.models.dataset_version import DatasetVersionTable
from app.models.finetune import FineTuneRunTable
from app.models.ledger import LedgerEntry
from app.models.run import RunTable
from app.services import audit, dataset_versions, ledger, model_identity, task_versions

router = APIRouter(prefix="/adapters", tags=["adapters"])

_BACKEND_ROOT = Path(__file__).resolve().parent.parent.parent

# Which status an adapter may move to from which. "trained" is set only by
# the fine-tune flow. Nothing moves backwards: a published adapter that
# should no longer be used is deprecated, not un-published, so the record
# of it having been published stays true.
_TRANSITIONS: dict[str, set[str]] = {
    "draft": {"validated", "deprecated"},
    "trained": {"validated", "deprecated"},
    "validated": {"published", "deprecated"},
    "published": {"deprecated"},
    "deprecated": set(),
}

# Fields that may still change once an adapter has left draft.
_MUTABLE_AFTER_DRAFT = {"name"}


class StatusChange(BaseModel):
    status: AdapterStatus
    actor: str
    # What the decision rests on: an evaluation, a review, a ticket.
    note: str = ""


def adapter_fingerprint(adapter: Adapter) -> str:
    """sha256 over what an adapter is, for its ledger entries."""
    data = adapter.model_dump(by_alias=True, mode="json")
    # Added with task versions; left out when unset so adapters from
    # before then fingerprint exactly as they did.
    for key in ("taskVersion", "taskHash"):
        if data.get(key) is None:
            data.pop(key, None)
    return audit.sha256_text(audit.canonical_json(data))


def _pin_task_version(session: Session, adapter: Adapter) -> None:
    """Fill the task hash from the version the adapter names (never from
    the client), or refuse a version that does not exist."""
    if adapter.task_version is None:
        adapter.task_hash = None
        return
    version = task_versions.get_version(session, adapter.task_type, adapter.task_version)
    if version is None:
        raise HTTPException(
            status_code=422,
            detail=f"Task {adapter.task_type!r} has no published v{adapter.task_version}.",
        )
    adapter.task_hash = version.content_hash


def _cited_by_runs(session: Session, adapter_id: str) -> bool:
    for run in session.exec(select(RunTable)).all():
        for entry in run.trace or []:
            if entry.get("adapter_id") == adapter_id or entry.get("adapterId") == adapter_id:
                return True
    return False


@router.get("", response_model=list[Adapter], response_model_by_alias=True)
def list_adapters(session: Session = Depends(get_session)) -> list[Adapter]:
    rows = session.exec(select(AdapterTable)).all()
    return [row.to_api() for row in rows]


@router.get("/{adapter_id}", response_model=Adapter, response_model_by_alias=True)
def get_adapter(
    adapter_id: str, session: Session = Depends(get_session)
) -> Adapter:
    row = session.get(AdapterTable, adapter_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Adapter not found")
    return row.to_api()


@router.get(
    "/{adapter_id}/history",
    response_model=list[LedgerEntry],
    response_model_by_alias=True,
)
def adapter_history(
    adapter_id: str, session: Session = Depends(get_session)
) -> list[LedgerEntry]:
    """Every status change of this adapter, from the ledger."""
    return ledger.entries_for(session, adapter_id)


def _training_run(session: Session, adapter_id: str) -> FineTuneRunTable | None:
    return session.exec(
        select(FineTuneRunTable).where(FineTuneRunTable.produced_adapter_id == adapter_id)
    ).first()


@router.get("/{adapter_id}/lineage")
def adapter_lineage(adapter_id: str, session: Session = Depends(get_session)) -> dict:
    """Adapter -> fine-tune run -> dataset version and its hash.

    `known: false` for adapters registered by hand or trained before
    dataset versions: they carry no machine-checkable lineage.
    """
    if session.get(AdapterTable, adapter_id) is None:
        raise HTTPException(status_code=404, detail="Adapter not found")
    run = _training_run(session, adapter_id)
    if run is None or run.dataset_version_id is None:
        return {
            "adapterId": adapter_id,
            "known": False,
            "fineTuneRunId": run.id if run else None,
            "datasetId": run.dataset_id if run else None,
        }
    version = session.get(DatasetVersionTable, run.dataset_version_id)
    return {
        "adapterId": adapter_id,
        "known": True,
        "fineTuneRunId": run.id,
        "datasetId": run.dataset_id,
        "datasetVersionId": run.dataset_version_id,
        "datasetVersion": run.dataset_version,
        "datasetHash": run.dataset_hash,
        "datasetFrozen": run.dataset_hash is not None,
        "splitCounts": run.split_counts,
        # Does the version still hash to what the run recorded?
        "datasetIntact": (
            version is not None
            and run.dataset_hash is not None
            and version.content_hash == run.dataset_hash
            and dataset_versions.verify(version)
        ),
    }


@router.post(
    "",
    response_model=Adapter,
    response_model_by_alias=True,
    status_code=status.HTTP_201_CREATED,
)
def create_adapter(
    payload: Adapter, session: Session = Depends(get_session)
) -> Adapter:
    if session.get(AdapterTable, payload.id) is not None:
        raise HTTPException(
            status_code=409, detail=f"Adapter {payload.id} already exists"
        )
    if payload.status != "draft":
        raise HTTPException(
            status_code=422,
            detail=(
                "A registered adapter starts as a draft. Trained adapters come "
                "from the fine-tune flow; validation and publication go "
                "through POST /adapters/{id}/status."
            ),
        )
    # The weights hash is computed here, never taken from the client.
    payload.weights_sha256 = model_identity.weights_sha256(payload.weights_path)
    _pin_task_version(session, payload)
    row = AdapterTable.from_api(payload)
    session.add(row)
    session.commit()
    session.refresh(row)
    return row.to_api()


@router.put(
    "/{adapter_id}",
    response_model=Adapter,
    response_model_by_alias=True,
)
def replace_adapter(
    adapter_id: str,
    payload: Adapter,
    session: Session = Depends(get_session),
) -> Adapter:
    if adapter_id != payload.id:
        raise HTTPException(status_code=400, detail="Adapter ID mismatch")
    existing = session.get(AdapterTable, adapter_id)
    if existing is None:
        raise HTTPException(status_code=404, detail="Adapter not found")
    current = existing.to_api()
    if payload.status != current.status:
        raise HTTPException(
            status_code=409,
            detail="Change an adapter's status through POST /adapters/{id}/status.",
        )
    if current.status != "draft":
        before = current.model_dump()
        after = payload.model_dump()
        changed = sorted(
            k
            for k in before
            if k not in _MUTABLE_AFTER_DRAFT
            and k != "weights_sha256"
            and before[k] != after[k]
        )
        if changed:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Adapter {adapter_id} is {current.status}; only its name "
                    f"can change. Refused: {', '.join(changed)}. Train or "
                    "register a new version instead."
                ),
            )
        payload.weights_sha256 = current.weights_sha256
        payload.task_hash = current.task_hash
    else:
        payload.weights_sha256 = model_identity.weights_sha256(payload.weights_path)
        _pin_task_version(session, payload)
    session.delete(existing)
    session.flush()
    new_row = AdapterTable.from_api(payload)
    session.add(new_row)
    session.commit()
    session.refresh(new_row)
    return new_row.to_api()


@router.post(
    "/{adapter_id}/status",
    response_model=Adapter,
    response_model_by_alias=True,
)
def change_status(
    adapter_id: str,
    payload: StatusChange,
    session: Session = Depends(get_session),
) -> Adapter:
    row = session.get(AdapterTable, adapter_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Adapter not found")
    actor = payload.actor.strip()
    note = payload.note.strip()
    if not actor:
        raise HTTPException(status_code=422, detail="Say who is making this change.")
    if payload.status not in _TRANSITIONS.get(row.status, set()):
        allowed = sorted(_TRANSITIONS.get(row.status, set())) or ["none"]
        raise HTTPException(
            status_code=409,
            detail=(
                f"Adapter {adapter_id} is {row.status}; it can move to: "
                f"{', '.join(allowed)}."
            ),
        )
    if payload.status in {"validated", "published"}:
        if not note:
            raise HTTPException(
                status_code=422,
                detail=f"Say what {payload.status!r} rests on (evaluation, review, ticket).",
            )
        training = _training_run(session, adapter_id)
        if (
            training is not None
            and training.dataset_version_id is not None
            and training.dataset_hash is None
        ):
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Adapter {adapter_id} was trained on a draft dataset version "
                    f"(v{training.dataset_version}), which can still change. Freeze "
                    "the version and train again to get an adapter that can be "
                    f"{payload.status}."
                ),
            )
        actual = model_identity.weights_sha256(row.weights_path)
        if actual is None:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Adapter {adapter_id} has no weights on disk, so there is "
                    "nothing to validate."
                ),
            )
        if row.weights_sha256 and row.weights_sha256 != actual:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Adapter {adapter_id}'s weights no longer match the hash "
                    "registered at training. Retrain or register a new version."
                ),
            )
        # Pin now if training predates weight hashing: what was validated
        # is exactly these files.
        row.weights_sha256 = actual
    previous = row.status
    row.status = payload.status
    session.add(row)
    session.flush()
    ledger.append(
        session,
        event="adapter.status",
        subject_id=adapter_id,
        subject_hash=adapter_fingerprint(row.to_api()),
        actor=actor,
        note=f"{previous} -> {payload.status}" + (f": {note}" if note else ""),
    )
    session.commit()
    session.refresh(row)
    return row.to_api()


@router.delete("/{adapter_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_adapter(
    adapter_id: str, session: Session = Depends(get_session)
) -> None:
    row = session.get(AdapterTable, adapter_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Adapter not found")
    # Validated and published adapters, and any adapter a run cites, are
    # part of the audit trail: deprecate them instead.
    if row.status not in {"draft", "trained"}:
        raise HTTPException(
            status_code=409,
            detail=f"Adapter {adapter_id} is {row.status}; deprecate it instead of deleting it.",
        )
    if _cited_by_runs(session, adapter_id):
        raise HTTPException(
            status_code=409,
            detail=(
                f"Runs cite adapter {adapter_id}, so their records need it. "
                "Deprecate it instead of deleting it."
            ),
        )

    # Drop any LoRA weights from disk so the next training run for the
    # same id starts clean. Only does anything for HF-trained adapters.
    if row.weights_path:
        weights_dir = _BACKEND_ROOT / row.weights_path
        if weights_dir.exists() and weights_dir.is_dir():
            shutil.rmtree(weights_dir, ignore_errors=True)

    session.delete(row)
    session.commit()
