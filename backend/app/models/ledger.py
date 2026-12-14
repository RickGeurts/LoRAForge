"""The integrity ledger: an append-only, hash-chained event log.

A run's record hash sits in the same row as the evidence it covers, so on
its own it only detects accidents: whoever can write the database can
change a run and recompute its hash. The ledger closes that gap. Every
event that fixes or changes what the record says (a run recorded, a review
signed, a run voided, an adapter promoted) is appended here with the hash
of the subject at that moment and the hash of the previous entry. Editing
or removing any past entry breaks every link after it, and an exported
chain head lets someone outside the app check that history up to that
point has not been rewritten.

Entries are never updated or deleted: SQLite triggers refuse it (see
`app.db`). That is a guard rail, not a proof; the proof is the chain plus
an anchored head.
"""
from datetime import datetime
from typing import Literal

from pydantic import BaseModel
from pydantic import Field as PydanticField
from sqlmodel import Field, SQLModel

LedgerEvent = Literal[
    # A run was stored for the first time (parked or finished).
    "run.recorded",
    # A reviewer signed off a parked run; the record was re-hashed.
    "run.reviewed",
    # A run was withdrawn. It stays in the database and the chain.
    "run.voided",
    # A run that existed before the ledger, entered when the ledger
    # first saw it. Says nothing about the run's history before that.
    "run.backfilled",
    # An adapter's governance status changed (validated, published...).
    "adapter.status",
    # A dataset version was frozen; subject hash is its content hash.
    "dataset.frozen",
    # A dataset's rows from before versions existed, frozen as its v1.
    "dataset.backfilled",
    # A task version was published; subject hash is its content hash.
    "task.published",
    # A task from before versions existed, frozen as its v1.
    "task.backfilled",
    # A task was archived or restored; subject hash is its latest version's.
    "task.archived",
    "task.restored",
]

# Bumped if the way an entry is hashed ever changes, so entries written
# under an older scheme still verify under the rules they were written by.
LEDGER_SCHEME = "ledger-v1"
GENESIS_HASH = "0" * 64


class LedgerEntry(BaseModel):
    seq: int
    scheme: str
    event: LedgerEvent
    subject_id: str = PydanticField(alias="subjectId")
    # Hash of the subject (run record hash, adapter fingerprint) as it
    # stood when the event happened.
    subject_hash: str = PydanticField(alias="subjectHash")
    actor: str
    note: str = ""
    at: datetime
    prev_hash: str = PydanticField(alias="prevHash")
    entry_hash: str = PydanticField(alias="entryHash")

    model_config = {"populate_by_name": True}


class LedgerEntryTable(SQLModel, table=True):
    __tablename__ = "ledger_entry"

    seq: int = Field(primary_key=True)
    scheme: str
    event: str
    subject_id: str = Field(index=True)
    subject_hash: str
    actor: str
    note: str = ""
    at: datetime
    prev_hash: str
    entry_hash: str

    def to_api(self) -> LedgerEntry:
        return LedgerEntry(
            seq=self.seq,
            scheme=self.scheme,
            event=self.event,  # type: ignore[arg-type]
            subjectId=self.subject_id,
            subjectHash=self.subject_hash,
            actor=self.actor,
            note=self.note,
            at=self.at,
            prevHash=self.prev_hash,
            entryHash=self.entry_hash,
        )
