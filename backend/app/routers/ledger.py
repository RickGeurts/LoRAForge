"""Read-only views of the integrity ledger. There is no write endpoint:
entries are appended only as a side effect of the events they record."""
from typing import Any

from fastapi import APIRouter, Depends
from sqlmodel import Session, select

from app.db import get_session
from app.models.ledger import LedgerEntry, LedgerEntryTable
from app.services import ledger

router = APIRouter(prefix="/ledger", tags=["ledger"])


@router.get("", response_model=list[LedgerEntry], response_model_by_alias=True)
def list_entries(
    subject: str | None = None,
    after: int = 0,
    limit: int = 200,
    session: Session = Depends(get_session),
) -> list[LedgerEntry]:
    query = select(LedgerEntryTable).where(LedgerEntryTable.seq > after)
    if subject:
        query = query.where(LedgerEntryTable.subject_id == subject)
    rows = session.exec(
        query.order_by(LedgerEntryTable.seq).limit(max(1, min(limit, 1000)))  # type: ignore[arg-type]
    ).all()
    return [r.to_api() for r in rows]


@router.get("/head")
def get_head(session: Session = Depends(get_session)) -> dict[str, Any]:
    """The current chain head, with the chain's verification verdict.

    This is the value to file outside the app.
    """
    return {**ledger.head(session), "chain": ledger.verify_chain(session)}


@router.get("/verify")
def verify(session: Session = Depends(get_session)) -> dict[str, Any]:
    return ledger.verify_chain(session)
