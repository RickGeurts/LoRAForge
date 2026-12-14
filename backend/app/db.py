import os
from collections.abc import Iterator
from pathlib import Path

from sqlalchemy import text
from sqlmodel import Session, SQLModel, create_engine

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
DATA_DIR.mkdir(exist_ok=True)
# Overridable so the test suite can run against a throwaway file instead
# of the analyst's working database — an audit trail is a poor place to
# discover that a test wrote to it.
DB_PATH = Path(os.environ.get("LORAFORGE_DB_PATH") or (DATA_DIR / "loraforge.db"))

engine = create_engine(
    f"sqlite:///{DB_PATH}",
    connect_args={"check_same_thread": False},
)

# Tiny in-place schema patches for columns added after a table was first
# created. SQLite's CREATE TABLE IF NOT EXISTS won't add new columns to an
# existing table, so we ALTER manually. When churn slows down, replace this
# with Alembic.
_COLUMN_PATCHES: dict[str, dict[str, str]] = {
    "run": {
        "trace": "JSON DEFAULT '[]'",
        "review": "JSON DEFAULT NULL",
        "resume_state": "JSON DEFAULT NULL",
        "workflow_snapshot": "JSON DEFAULT NULL",
        "record_hash": "TEXT DEFAULT NULL",
        "project_id": "TEXT DEFAULT NULL",
        "initiator": "TEXT DEFAULT NULL",
        "purpose": "TEXT DEFAULT 'decision'",
        "voided_at": "DATETIME DEFAULT NULL",
        "voided_by": "TEXT DEFAULT NULL",
        "void_reason": "TEXT DEFAULT NULL",
    },
    "workflow": {"project_id": "TEXT DEFAULT NULL"},
    "failure_ontology": {
        "project_id": "TEXT DEFAULT NULL",
        "extends_id": "TEXT DEFAULT NULL",
        "extends_version": "TEXT DEFAULT NULL",
        "inherited_layout": "JSON DEFAULT '{}'",
    },
    "finetune_run": {
        "training_pairs": "JSON DEFAULT '[]'",
        "progress": "REAL DEFAULT 0.0",
        "current_step": "INTEGER DEFAULT 0",
        "total_steps": "INTEGER DEFAULT 0",
        "current_epoch": "INTEGER DEFAULT 0",
        "error": "TEXT DEFAULT NULL",
        "dataset_version_id": "TEXT DEFAULT NULL",
        "dataset_version": "INTEGER DEFAULT NULL",
        "dataset_hash": "TEXT DEFAULT NULL",
        "split_counts": "JSON DEFAULT NULL",
    },
    "adapter": {
        "weights_path": "TEXT DEFAULT NULL",
        "weights_sha256": "TEXT DEFAULT NULL",
        "task_version": "INTEGER DEFAULT NULL",
        "task_hash": "TEXT DEFAULT NULL",
    },
    "task": {
        "kind": "TEXT DEFAULT 'generator'",
        "labels": "JSON DEFAULT '[]'",
        "label_definitions": "JSON DEFAULT '{}'",
        "label_aliases": "JSON DEFAULT '{}'",
        "positive_label": "TEXT DEFAULT NULL",
        "unmatched_answer": "TEXT DEFAULT 'review'",
        "archived_at": "DATETIME DEFAULT NULL",
        "archived_by": "TEXT DEFAULT NULL",
        "archive_reason": "TEXT DEFAULT NULL",
    },
    # NB: one entry per table — a second "dataset" key would silently
    # shadow this one and drop its patches.
    "dataset": {
        "rows": "JSON DEFAULT '[]'",
        "label_column": "TEXT DEFAULT 'label'",
        "text_column": "TEXT DEFAULT 'excerpt'",
        "rationale_column": "TEXT DEFAULT 'rationale'",
        "project_id": "TEXT DEFAULT NULL",
    },
}


def _existing_columns(conn, table: str) -> set[str]:
    rows = conn.exec_driver_sql(f"PRAGMA table_info({table})").fetchall()
    return {row[1] for row in rows}


def _apply_column_patches() -> None:
    with engine.begin() as conn:
        for table, columns in _COLUMN_PATCHES.items():
            existing = _existing_columns(conn, table)
            if not existing:
                continue  # table doesn't exist yet — create_all will handle it
            for column, ddl in columns.items():
                if column not in existing:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}"))


def init_db() -> None:
    # Import table models so SQLModel.metadata sees them before create_all.
    from app.models.adapter import AdapterTable  # noqa: F401
    from app.models.dataset import DatasetTable  # noqa: F401
    from app.models.dataset_version import DatasetVersionTable  # noqa: F401
    from app.models.failure_ontology import (  # noqa: F401
        FailureOntologyTable,
        FailureOntologyVersionTable,
    )
    from app.models.finetune import FineTuneRunTable  # noqa: F401
    from app.models.ledger import LedgerEntryTable  # noqa: F401
    from app.models.project import ProjectTable  # noqa: F401
    from app.models.run import RunTable  # noqa: F401
    from app.models.task import TaskTable, TaskVersionTable  # noqa: F401
    from app.models.workflow import WorkflowTable  # noqa: F401

    SQLModel.metadata.create_all(engine)
    _apply_column_patches()
    _protect_ledger()


# The ledger is append-only. These triggers make the database itself
# refuse to change or remove an entry, so no code path (or a stray SQL
# console) can do it by accident. Deliberate tampering can still drop the
# triggers; the hash chain and an exported head are what reveal that.
_LEDGER_TRIGGERS = (
    """CREATE TRIGGER IF NOT EXISTS ledger_entry_no_update
       BEFORE UPDATE ON ledger_entry
       BEGIN SELECT RAISE(ABORT, 'ledger entries are append-only'); END""",
    """CREATE TRIGGER IF NOT EXISTS ledger_entry_no_delete
       BEFORE DELETE ON ledger_entry
       BEGIN SELECT RAISE(ABORT, 'ledger entries are append-only'); END""",
)


def _protect_ledger() -> None:
    with engine.begin() as conn:
        for ddl in _LEDGER_TRIGGERS:
            conn.execute(text(ddl))


def get_session() -> Iterator[Session]:
    with Session(engine) as session:
        yield session
