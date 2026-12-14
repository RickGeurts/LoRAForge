"""Create, preview, freeze and resolve dataset versions.

See `app.models.dataset_version` for what a version is. The rules kept
here:

- A draft holds source rows and a recipe; both may change.
- Freezing applies the recipe, refuses when a check fails, stores the
  finished rows and split, hashes them with the column roles and the
  task's label set, and appends a `dataset.frozen` ledger entry in the
  same transaction. A frozen version never changes again.
- The hash covers rows, split, column roles and labels (decision 2). The
  recipe gets its own hash: it says how the rows were made, not what
  they are.
"""
from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from sqlmodel import Session, select

from app.models.dataset import Dataset, DatasetTable
from app.models.dataset_version import DatasetVersionTable
from app.models.task import Task
from app.services import audit, ledger
from app.services.dataset_recipe import (
    ColumnRoles,
    Recipe,
    RecipeResult,
    apply_recipe,
)

# dataset-v2: the label part names a published task version and its hash
# instead of copying the label list. Versions frozen under dataset-v1 keep
# verifying under v1; the scheme is read off the shape of `labels`.
DATASET_HASH_SCHEME = "dataset-v2"
_LEGACY_HASH_SCHEME = "dataset-v1"
# Suffix the generator windowing adds to a pair's row id (finetune_executor).
_WINDOW_SUFFIX = re.compile(r"#[wn]\d+$")
# How many excluded rows a stored report keeps. The funnel counts all of
# them; the list is for reading, and a 50k-row file could exclude most.
_REPORT_EXCLUDED_LIMIT = 2_000


class VersionError(ValueError):
    """A request the version rules refuse (maps to HTTP 409)."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _task(session: Session, task_id: str | None) -> Task | None:
    """The task's latest published version (the working copy for a task
    never published): labels are checked and pinned against it."""
    from app.services import task_versions

    return task_versions.published(session, task_id)


def labels_snapshot(task: Task | None, task_id: str | None) -> dict[str, Any]:
    """What a version's hash records about the labels it was built for.

    A published task version is pinned by number and content hash. A task
    that was never published (or is missing) keeps the older shape, with
    the label list itself, hashed under dataset-v1.
    """
    if task is not None and task.version is not None and task.content_hash:
        return {
            "taskId": task.id,
            "taskVersion": task.version,
            "taskHash": task.content_hash,
        }
    if task is None:
        return {"taskId": task_id, "kind": None, "labels": []}
    return {
        "taskId": task.id,
        "kind": task.kind,
        "labels": sorted(l.strip() for l in task.labels if l and l.strip()),
    }


def roles_snapshot(roles: ColumnRoles) -> dict[str, Any]:
    return {"text": roles.text, "label": roles.label, "rationale": roles.rationale}


def content_hash(
    rows: list[dict[str, Any]],
    splits: dict[str, str] | None,
    roles: dict[str, Any],
    labels: dict[str, Any],
) -> str:
    scheme = DATASET_HASH_SCHEME if "taskVersion" in (labels or {}) else _LEGACY_HASH_SCHEME
    return audit.sha256_text(
        audit.canonical_json(
            {
                "scheme": scheme,
                "rows": rows,
                "splits": splits,
                "roles": roles,
                "labels": labels,
            }
        )
    )


def recipe_hash(recipe: Recipe) -> str:
    return audit.sha256_text(audit.canonical_json(recipe.dump()))


def verify(row: DatasetVersionTable) -> bool:
    """Does a frozen version still hash to what was recorded?"""
    if row.status != "frozen" or not row.content_hash:
        return False
    return (
        content_hash(row.rows or [], row.splits, row.roles or {}, row.labels or {})
        == row.content_hash
    )


# ── Reading ──────────────────────────────────────────────────────────────


def versions_of(session: Session, dataset_id: str) -> list[DatasetVersionTable]:
    return list(
        session.exec(
            select(DatasetVersionTable)
            .where(DatasetVersionTable.dataset_id == dataset_id)
            .order_by(DatasetVersionTable.version)  # type: ignore[arg-type]
        ).all()
    )


def get_version(session: Session, dataset_id: str, version_id: str) -> DatasetVersionTable:
    row = session.get(DatasetVersionTable, version_id)
    if row is None or row.dataset_id != dataset_id:
        raise LookupError(f"Version {version_id} not found on dataset {dataset_id}")
    return row


def latest_frozen(session: Session, dataset_id: str) -> DatasetVersionTable | None:
    frozen = [v for v in versions_of(session, dataset_id) if v.status == "frozen"]
    return frozen[-1] if frozen else None


def _next_number(session: Session, dataset_id: str) -> int:
    existing = versions_of(session, dataset_id)
    return (existing[-1].version + 1) if existing else 1


# ── Drafts ───────────────────────────────────────────────────────────────


def default_recipe(dataset: DatasetTable, columns: list[str]) -> Recipe:
    """A starting recipe: the dataset's column mapping, guessed if absent."""

    def pick(preferred: str | None, *guesses: str) -> str | None:
        if preferred and preferred in columns:
            return preferred
        lowered = {c.lower(): c for c in columns}
        for g in guesses:
            if g in lowered:
                return lowered[g]
        return preferred

    roles = ColumnRoles(
        text=pick(dataset.text_column, "excerpt", "text", "clause", "clause text", "document_text") or "excerpt",
        label=pick(dataset.label_column, "label", "labels", "class", "decision") or "label",
        rationale=pick(dataset.rationale_column, "rationale", "note", "explanation"),
        rowId=next((c for c in columns if c.lower() in {"rowid", "id", "isin"}), None),
    )
    if roles.rationale and roles.rationale not in columns:
        roles.rationale = None
    return Recipe(roles=roles)


def create_draft(
    session: Session,
    dataset: DatasetTable,
    *,
    source: dict[str, Any],
    columns: list[str],
    rows: list[dict[str, Any]],
    actor: str | None,
    recipe: Recipe | None = None,
    note: str = "",
) -> DatasetVersionTable:
    version = DatasetVersionTable(
        id=f"dsv_{uuid.uuid4().hex[:10]}",
        dataset_id=dataset.id,
        version=_next_number(session, dataset.id),
        status="draft",
        source=source,
        columns=columns,
        source_rows=rows,
        recipe=(recipe or default_recipe(dataset, columns)).dump(),
        row_count=len(rows),
        created_at=_now(),
        created_by=actor,
        note=note,
    )
    session.add(version)
    session.flush()
    return version


def derive_draft(
    session: Session, dataset: DatasetTable, parent: DatasetVersionTable, actor: str | None
) -> DatasetVersionTable:
    """A new draft that starts from a frozen version's finished rows."""
    if parent.status != "frozen":
        raise VersionError("Start a new version from a frozen one.")
    rows = [dict(r) for r in parent.rows or []]
    columns: list[str] = []
    for r in rows:
        for k in r:
            if k not in columns:
                columns.append(k)
    parent_recipe = Recipe.model_validate(parent.recipe or {})
    recipe = Recipe(
        roles=ColumnRoles(
            text=parent_recipe.roles.text,
            label=parent_recipe.roles.label,
            rationale=parent_recipe.roles.rationale,
            rowId="rowId",
        ),
        split=parent_recipe.split,
    )
    if recipe.split is not None and parent.splits:
        recipe.split.keep_test_from = parent.id
    return create_draft(
        session,
        dataset,
        source={
            "kind": "derived",
            "parentVersionId": parent.id,
            "parentVersion": parent.version,
            "parentHash": parent.content_hash,
            "fingerprint": parent.content_hash,
            "rowsRead": len(rows),
        },
        columns=columns,
        rows=rows,
        actor=actor,
        recipe=recipe,
    )


def set_recipe(row: DatasetVersionTable, recipe: Recipe) -> None:
    if row.status != "draft":
        raise VersionError(
            f"Version {row.version} is frozen; start a new version to change it."
        )
    row.recipe = recipe.dump()


def _keep_test(session: Session, row: DatasetVersionTable, recipe: Recipe) -> set[str]:
    ref = recipe.split.keep_test_from if recipe.split else None
    if not ref:
        return set()
    other = session.get(DatasetVersionTable, ref)
    if other is None or other.dataset_id != row.dataset_id or not other.splits:
        raise VersionError(f"keepTestFrom: {ref} is not a split version of this dataset.")
    return {rid for rid, part in other.splits.items() if part == "test"}


def run_recipe(
    session: Session, row: DatasetVersionTable, recipe: Recipe | None = None
) -> tuple[Recipe, RecipeResult]:
    """Apply a recipe (the stored one by default) to a draft's source rows."""
    if row.status != "draft":
        raise VersionError("Only a draft has a recipe to run; this version is frozen.")
    recipe = recipe or Recipe.model_validate(row.recipe or {})
    dataset = session.get(DatasetTable, row.dataset_id)
    task = _task(session, dataset.task_type if dataset else None)
    result = apply_recipe(
        list(row.source_rows or []), recipe, task, keep_test=_keep_test(session, row, recipe)
    )
    return recipe, result


def preview(
    session: Session, row: DatasetVersionTable, recipe: Recipe | None = None, *, sample_rows: int = 20
) -> dict[str, Any]:
    recipe, result = run_recipe(session, row, recipe)
    report = result.report(recipe.roles.label, excluded_limit=200)
    report["rows"] = [
        {**r, "_split": (result.splits or {}).get(r["rowId"])} for r in result.rows[:sample_rows]
    ]
    report["rowCount"] = len(result.rows)
    report["canFreeze"] = not result.failed
    return report


# ── Freeze ───────────────────────────────────────────────────────────────


def freeze(
    session: Session, row: DatasetVersionTable, *, actor: str, note: str = ""
) -> DatasetVersionTable:
    """Apply the recipe, store the result for good, and ledger it.

    The caller commits: the version and its ledger entry land together.
    """
    if row.status != "draft":
        raise VersionError(f"Version {row.version} is already frozen.")
    actor = actor.strip()
    if not actor:
        raise ValueError("Say who is freezing this version.")
    recipe, result = run_recipe(session, row)
    if result.failed:
        failures = "; ".join(c.message for c in result.checks if c.level == "fail")
        raise VersionError(f"Can't freeze: {failures}")

    dataset = session.get(DatasetTable, row.dataset_id)
    assert dataset is not None
    task = _task(session, dataset.task_type)
    roles = roles_snapshot(recipe.roles)
    labels = labels_snapshot(task, dataset.task_type)
    digest = content_hash(result.rows, result.splits, roles, labels)

    row.rows = result.rows
    row.splits = result.splits
    row.roles = roles
    row.labels = labels
    row.report = result.report(recipe.roles.label, excluded_limit=_REPORT_EXCLUDED_LIMIT)
    row.content_hash = digest
    row.recipe_hash = recipe_hash(recipe)
    row.row_count = len(result.rows)
    row.status = "frozen"
    row.frozen_at = _now()
    row.frozen_by = actor
    if note:
        row.note = note
    row.source_rows = []
    session.add(row)

    _mirror(dataset, row)
    session.add(dataset)
    session.flush()
    ledger.append(
        session,
        event="dataset.frozen",
        subject_id=row.id,
        subject_hash=digest,
        actor=actor,
        note=(
            f"{dataset.id} v{row.version} frozen: {row.row_count} rows; "
            f"recipe sha256 {row.recipe_hash}" + (f": {note}" if note else "")
        ),
    )
    return row


def _mirror(dataset: DatasetTable, version: DatasetVersionTable) -> None:
    """Keep the dataset row showing its latest frozen version, so readers
    that predate versions (and the dataset page) see the current rows."""
    roles = version.roles or {}
    dataset.rows = list(version.rows or [])
    dataset.row_count = version.row_count
    dataset.text_column = roles.get("text") or dataset.text_column
    dataset.label_column = roles.get("label") or dataset.label_column
    dataset.rationale_column = roles.get("rationale")


# ── Backfill ─────────────────────────────────────────────────────────────


def backfill_datasets(session: Session) -> int:
    """Freeze each pre-version dataset's rows as its v1.

    The rows are taken as they stand, with no recipe applied and no
    row-level split (fine-tuning keeps its legacy split for them). The
    ledger entry is `dataset.backfilled`: it vouches for the rows from
    now on and says nothing about their history before. Datasets without
    rows (metadata-only entries) get no version.
    """
    count = 0
    for dataset in session.exec(select(DatasetTable)).all():
        if not dataset.rows or versions_of(session, dataset.id):
            continue
        rows = []
        for i, r in enumerate(dataset.rows):
            r = dict(r)
            if not isinstance(r.get("rowId"), str) or not r["rowId"]:
                r["rowId"] = f"r{i + 1:05d}"
            rows.append(r)
        recipe = Recipe(
            roles=ColumnRoles(
                text=dataset.text_column or "excerpt",
                label=dataset.label_column or "label",
                rationale=dataset.rationale_column,
                rowId="rowId",
            ),
            split=None,
        )
        task = _task(session, dataset.task_type)
        roles = roles_snapshot(recipe.roles)
        labels = labels_snapshot(task, dataset.task_type)
        digest = content_hash(rows, None, roles, labels)
        columns: list[str] = []
        for r in rows:
            for k in r:
                if k not in columns:
                    columns.append(k)
        now = _now()
        version = DatasetVersionTable(
            id=f"dsv_{uuid.uuid4().hex[:10]}",
            dataset_id=dataset.id,
            version=1,
            status="frozen",
            source={"kind": "backfill", "sourceType": dataset.source_type, "rowsRead": len(rows)},
            columns=columns,
            source_rows=[],
            recipe=recipe.dump(),
            rows=rows,
            splits=None,
            roles=roles,
            labels=labels,
            report={"funnel": [{"stage": "source", "label": "Rows as stored", "rows": len(rows)}],
                    "excluded": [], "excludedTotal": 0, "checks": [], "splitCounts": None,
                    "labelMix": {}},
            content_hash=digest,
            recipe_hash=recipe_hash(recipe),
            row_count=len(rows),
            created_at=now,
            created_by="system",
            frozen_at=now,
            frozen_by="system",
            note="Existing rows frozen when dataset versions were introduced.",
        )
        session.add(version)
        dataset.rows = rows
        dataset.row_count = len(rows)
        session.add(dataset)
        session.flush()
        ledger.append(
            session,
            event="dataset.backfilled",
            subject_id=version.id,
            subject_hash=digest,
            actor="system",
            note=f"{dataset.id} v1 from {len(rows)} existing rows",
        )
        count += 1
    session.commit()
    return count


# ── Training data for a fine-tune ────────────────────────────────────────


@dataclass
class TrainingData:
    dataset: Dataset
    splits: dict[str, str] | None
    version_id: str | None
    version: int | None
    content_hash: str | None  # None: a draft, not decision-grade

    @property
    def frozen(self) -> bool:
        return self.content_hash is not None


def resolve_training_data(
    session: Session, dataset_id: str, version_id: str | None = None
) -> TrainingData:
    """The rows a fine-tune trains on.

    An explicit version wins. Otherwise the latest frozen version, then
    the latest draft (its recipe applied now; only good for test
    adapters), then — for a dataset with no versions at all — its rows.
    """
    dataset_row = session.get(DatasetTable, dataset_id)
    if dataset_row is None:
        raise LookupError(f"Dataset {dataset_id} not found")
    if version_id:
        version = get_version(session, dataset_id, version_id)
    else:
        all_versions = versions_of(session, dataset_id)
        frozen = [v for v in all_versions if v.status == "frozen"]
        version = frozen[-1] if frozen else (all_versions[-1] if all_versions else None)

    base = dataset_row.to_api()
    if version is None:
        return TrainingData(dataset=base, splits=None, version_id=None, version=None, content_hash=None)

    if version.status == "frozen":
        rows, splits, roles = list(version.rows or []), version.splits, version.roles or {}
        digest = version.content_hash
    else:
        recipe, result = run_recipe(session, version)
        if result.failed:
            failures = "; ".join(c.message for c in result.checks if c.level == "fail")
            raise VersionError(f"Draft v{version.version} can't be used: {failures}")
        rows, splits, roles = result.rows, result.splits, roles_snapshot(recipe.roles)
        digest = None
    dataset = base.model_copy(
        update={
            "rows": rows,
            "row_count": len(rows),
            "text_column": roles.get("text") or base.text_column,
            "label_column": roles.get("label") or base.label_column,
            "rationale_column": roles.get("rationale"),
        }
    )
    return TrainingData(
        dataset=dataset,
        splits=splits,
        version_id=version.id,
        version=version.version,
        content_hash=digest,
    )


def split_of(row_id: str | None, splits: dict[str, str] | None) -> str | None:
    """Which part a training pair belongs to. Window pairs carry
    `<rowId>#w0`; they follow the row they were cut from."""
    if splits is None or row_id is None:
        return None
    return splits.get(_WINDOW_SUFFIX.sub("", row_id))
