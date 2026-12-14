"""Append to, verify and export the integrity ledger.

See `app.models.ledger` for why the ledger exists. In short: each entry
carries the previous entry's hash, so the chain shows whether history was
rewritten; the subject hash ties an entry to the exact run record (or
adapter state) it vouches for.

What this proves, and what it doesn't: the chain makes edits and
deletions *evident*, not impossible. Someone with write access to the
database could rebuild the whole chain from the point they changed. The
defence against that is the chain head exported and filed outside the
app (`GET /ledger/head`, and in every audit export): a rebuilt chain will
not reproduce a head someone already holds.
"""
from __future__ import annotations

from datetime import datetime, timezone
from threading import Lock
from typing import Any

from sqlmodel import Session, select

from app.models.ledger import (
    GENESIS_HASH,
    LEDGER_SCHEME,
    LedgerEntry,
    LedgerEntryTable,
    LedgerEvent,
)
from app.services import audit

# One writer at a time: two appends reading the same tail would fork the
# chain. The primary key on `seq` turns any race that slips past this
# into a failed insert rather than a fork.
_append_lock = Lock()


def _entry_core(
    *,
    seq: int,
    scheme: str,
    event: str,
    subject_id: str,
    subject_hash: str,
    actor: str,
    note: str,
    at: datetime,
    prev_hash: str,
) -> dict[str, Any]:
    return {
        "scheme": scheme,
        "seq": seq,
        "event": event,
        "subjectId": subject_id,
        "subjectHash": subject_hash,
        "actor": actor,
        "note": note,
        "at": audit.iso_utc(at),
        "prevHash": prev_hash,
    }


def entry_hash(row: LedgerEntryTable) -> str:
    """Recompute an entry's hash from its stored fields."""
    if row.scheme != LEDGER_SCHEME:
        raise ValueError(f"unknown ledger scheme {row.scheme!r}")
    return audit.sha256_text(
        audit.canonical_json(
            _entry_core(
                seq=row.seq,
                scheme=row.scheme,
                event=row.event,
                subject_id=row.subject_id,
                subject_hash=row.subject_hash,
                actor=row.actor,
                note=row.note,
                at=row.at,
                prev_hash=row.prev_hash,
            )
        )
    )


def _tail(session: Session) -> LedgerEntryTable | None:
    return session.exec(
        select(LedgerEntryTable).order_by(LedgerEntryTable.seq.desc())  # type: ignore[attr-defined]
    ).first()


def append(
    session: Session,
    *,
    event: LedgerEvent,
    subject_id: str,
    subject_hash: str,
    actor: str,
    note: str = "",
    at: datetime | None = None,
) -> LedgerEntryTable:
    """Add an entry to the session. The caller commits.

    Committing together with the change the entry vouches for means the
    two land or fail as one: a run is never stored without its entry.
    """
    with _append_lock:
        tail = _tail(session)
        seq = (tail.seq + 1) if tail else 1
        prev = tail.entry_hash if tail else GENESIS_HASH
        at = at or datetime.now(timezone.utc)
        row = LedgerEntryTable(
            seq=seq,
            scheme=LEDGER_SCHEME,
            event=event,
            subject_id=subject_id,
            subject_hash=subject_hash,
            actor=actor,
            note=note,
            at=at,
            prev_hash=prev,
            entry_hash="",
        )
        row.entry_hash = entry_hash(row)
        session.add(row)
        session.flush()
        return row


def entries_for(session: Session, subject_id: str) -> list[LedgerEntry]:
    rows = session.exec(
        select(LedgerEntryTable)
        .where(LedgerEntryTable.subject_id == subject_id)
        .order_by(LedgerEntryTable.seq)  # type: ignore[arg-type]
    ).all()
    return [r.to_api() for r in rows]


def head(session: Session) -> dict[str, Any]:
    """The chain head: what to file outside the app to anchor history."""
    tail = _tail(session)
    if tail is None:
        return {
            "scheme": LEDGER_SCHEME,
            "seq": 0,
            "entryHash": GENESIS_HASH,
            "at": None,
            "note": "The ledger is empty.",
        }
    return {
        "scheme": tail.scheme,
        "seq": tail.seq,
        "entryHash": tail.entry_hash,
        "at": audit.iso_utc(tail.at),
        "note": (
            "File this somewhere outside LoRA Forge (case file, email, "
            "document system). Any later rewrite of entries 1.."
            f"{tail.seq} will no longer lead to this hash."
        ),
    }


def verify_chain(session: Session) -> dict[str, Any]:
    """Walk the chain from the start and report the first broken link."""
    rows = session.exec(
        select(LedgerEntryTable).order_by(LedgerEntryTable.seq)  # type: ignore[arg-type]
    ).all()
    prev = GENESIS_HASH
    expected_seq = 1
    for row in rows:
        problem: str | None = None
        if row.seq != expected_seq:
            problem = f"entry {expected_seq} is missing (next is {row.seq})"
        elif row.prev_hash != prev:
            problem = f"entry {row.seq} does not link to entry {row.seq - 1}"
        else:
            try:
                if entry_hash(row) != row.entry_hash:
                    problem = f"entry {row.seq} was altered after it was written"
            except ValueError as exc:
                problem = f"entry {row.seq}: {exc}"
        if problem is not None:
            return {
                "verified": False,
                "entries": len(rows),
                "firstBrokenSeq": row.seq if row.seq == expected_seq else expected_seq,
                "note": f"Chain broken: {problem}. Entries from here on cannot be relied on.",
            }
        prev = row.entry_hash
        expected_seq += 1
    return {
        "verified": True,
        "entries": len(rows),
        "firstBrokenSeq": None,
        "note": (
            "Every entry links to the one before it and matches its hash."
            if rows
            else "The ledger is empty."
        ),
    }


def run_standing(session: Session, run_id: str, current_hash: str) -> dict[str, Any]:
    """How a run's current record relates to what the ledger vouched for.

    The record hash alone can be recomputed by whoever edits the row. The
    ledger entry was chained at the time, so a record that no longer
    matches its latest ledger entry was changed outside the app's own
    review flow.
    """
    entries = [
        e for e in entries_for(session, run_id) if e.event != "run.voided"
    ]
    voids = [e for e in entries_for(session, run_id) if e.event == "run.voided"]
    if not entries:
        return {
            "inLedger": False,
            "matchesLedger": None,
            "entries": [],
            "voided": None,
            "note": "This run has no ledger entry, so its history cannot be shown.",
        }
    latest = entries[-1]
    matches = latest.subject_hash == current_hash
    backfilled = entries[0].event == "run.backfilled"
    note = (
        "The record matches the hash the ledger chained for it"
        f" at entry {latest.seq}."
        if matches
        else (
            f"MISMATCH: the record differs from what ledger entry {latest.seq} "
            "vouched for. It was changed outside LoRA Forge's own flow."
        )
    )
    if backfilled:
        note += (
            " The run existed before the ledger and was entered at backfill;"
            " the ledger says nothing about its history before that."
        )
    return {
        "inLedger": True,
        "matchesLedger": matches,
        "entries": [e.model_dump(by_alias=True, mode="json") for e in entries + voids],
        "voided": voids[-1].model_dump(by_alias=True, mode="json") if voids else None,
        "note": note,
    }


def backfill_runs(session: Session) -> int:
    """Enter runs the ledger has never seen, oldest first. Returns count.

    Runs that predate the ledger (or were seeded at first start) get a
    `run.backfilled` entry carrying their hash as it stands now. A run
    stored before record hashing gets its hash computed here; the note
    says so, so the chain doesn't claim more than it knows.
    """
    from app.models.run import RunTable

    seen = set(
        session.exec(select(LedgerEntryTable.subject_id)).all()  # type: ignore[call-overload]
    )
    runs = [r for r in session.exec(select(RunTable)).all() if r.id not in seen]
    runs.sort(key=lambda r: (audit.iso_utc(r.started_at), r.id))
    for row in runs:
        api = row.to_api()
        if row.record_hash:
            subject_hash = row.record_hash
            note = "Entered at backfill with its stored record hash."
        else:
            subject_hash = audit.record_hash(api)
            note = (
                "Entered at backfill. The run had no stored record hash; "
                "this one was computed when the ledger first saw it."
            )
        append(
            session,
            event="run.backfilled",
            subject_id=row.id,
            subject_hash=subject_hash,
            actor="system",
            note=note,
        )
    if runs:
        session.commit()
    return len(runs)
