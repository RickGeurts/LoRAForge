"""Turn imported rows into training rows: the dataset recipe.

A recipe is the list of choices an analyst makes between "here is a file"
and "these rows train an adapter": which column holds what, how values
are cleaned, which rows are kept, how duplicates and sampling are handled
and how rows are split into train / validation / test.

Everything here is a pure function of (source rows, recipe, task): no
clock, no database, no unseeded randomness, so the same inputs always give
the same rows and the same split. That is what lets a frozen version's
hash mean something, and what lets the preview an analyst sees be exactly
what freezing stores.

Stages, in order: transforms -> computed columns -> row ids -> labels ->
filters -> dedup -> sample -> split. Every row a stage removes is listed
with the stage and the reason, so nothing disappears silently.
"""
from __future__ import annotations

import random
import re
import string
import zlib
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, model_validator
from pydantic import Field as PydanticField

from app.models.task import Task

SPLITS = ("train", "validation", "test")
# Rows that came from signed-off reviews are always trained on, never
# tested on: scoring a model on its own corrected outputs would flatter it.
REVIEWED_RUN_ORIGIN = "reviewed_run"


# ── Recipe schema ────────────────────────────────────────────────────────


class ColumnRoles(BaseModel):
    """Which column plays which part in a training pair."""

    text: str = "excerpt"
    label: str = "label"
    rationale: str | None = "rationale"
    # Column whose value becomes the row's id. None: use an existing
    # `rowId` field, else number the rows in source order.
    row_id: str | None = PydanticField(default=None, alias="rowId")
    # Columns left out of the finished rows.
    drop: list[str] = PydanticField(default_factory=list)

    model_config = {"populate_by_name": True}


class Transform(BaseModel):
    column: str
    op: Literal["trim", "lower", "upper", "underscore", "truncate", "replace", "map"]
    # truncate
    max_chars: int | None = PydanticField(default=None, alias="maxChars", ge=1)
    # replace
    find: str | None = None
    replace_with: str = PydanticField(default="", alias="replaceWith")
    # map: value -> new value; a null target drops the row.
    mapping: dict[str, str | None] = PydanticField(default_factory=dict)
    # map: what happens to values the mapping doesn't name.
    unmapped: Literal["keep", "drop"] = "keep"

    model_config = {"populate_by_name": True}

    @model_validator(mode="after")
    def _needs(self) -> "Transform":
        if self.op == "truncate" and self.max_chars is None:
            raise ValueError("truncate needs maxChars")
        if self.op == "replace" and not self.find:
            raise ValueError("replace needs find")
        return self


class ComputedColumn(BaseModel):
    """A new column built from others, e.g. "{Instrument}: {Clause text}"."""

    name: str
    template: str


class RowFilter(BaseModel):
    column: str
    op: Literal[
        "equals",
        "not_equals",
        "in",
        "not_in",
        "contains",
        "not_contains",
        "min_length",
        "max_length",
        "is_filled",
        "is_empty",
    ]
    value: Any = None


class Dedup(BaseModel):
    mode: Literal["off", "exact", "near"] = "off"
    # Word-trigram Jaccard similarity at or above which two rows count as
    # the same example (near mode only).
    threshold: float = PydanticField(default=0.9, ge=0.5, le=1.0)
    keep: Literal["first", "with_rationale"] = "first"
    # Column compared; defaults to the text role.
    column: str | None = None


class Sample(BaseModel):
    mode: Literal["all", "random", "per_label"] = "all"
    n: int | None = PydanticField(default=None, ge=1)
    seed: int = 42

    @model_validator(mode="after")
    def _needs_n(self) -> "Sample":
        if self.mode != "all" and self.n is None:
            raise ValueError(f"sample mode {self.mode!r} needs n")
        return self


class SplitConfig(BaseModel):
    strategy: Literal["random", "stratified", "group", "column"] = "random"
    train: float = PydanticField(default=0.9, ge=0.0, le=1.0)
    validation: float = PydanticField(default=0.1, ge=0.0, le=1.0)
    test: float = PydanticField(default=0.0, ge=0.0, le=1.0)
    seed: int = 42
    group_column: str | None = PydanticField(default=None, alias="groupColumn")
    split_column: str | None = PydanticField(default=None, alias="splitColumn")
    # Keep the test rows of an earlier version of this dataset in test,
    # so scores stay comparable across versions.
    keep_test_from: str | None = PydanticField(default=None, alias="keepTestFrom")

    model_config = {"populate_by_name": True}

    @model_validator(mode="after")
    def _valid(self) -> "SplitConfig":
        if self.strategy != "column":
            total = self.train + self.validation + self.test
            if abs(total - 1.0) > 1e-6:
                raise ValueError(
                    f"train + validation + test must add up to 1 (got {total:g})"
                )
        if self.strategy == "group" and not self.group_column:
            raise ValueError("split strategy 'group' needs groupColumn")
        if self.strategy == "column" and not self.split_column:
            raise ValueError("split strategy 'column' needs splitColumn")
        return self


class Recipe(BaseModel):
    roles: ColumnRoles = PydanticField(default_factory=ColumnRoles)
    transforms: list[Transform] = PydanticField(default_factory=list)
    computed: list[ComputedColumn] = PydanticField(default_factory=list)
    filters: list[RowFilter] = PydanticField(default_factory=list)
    dedup: Dedup = PydanticField(default_factory=Dedup)
    sample: Sample = PydanticField(default_factory=Sample)
    # None: no row-level split; fine-tuning uses its legacy 90/10 split
    # over pairs. Only backfilled versions are made this way: a new
    # recipe defaults to a seeded 90/10 split per row, which keeps every
    # window of one document on the same side.
    split: SplitConfig | None = PydanticField(default_factory=SplitConfig)

    def dump(self) -> dict[str, Any]:
        return self.model_dump(by_alias=True, mode="json")


# ── Result ───────────────────────────────────────────────────────────────


@dataclass
class Check:
    level: Literal["pass", "warn", "fail"]
    message: str

    def as_dict(self) -> dict[str, str]:
        return {"level": self.level, "message": self.message}


@dataclass
class RecipeResult:
    rows: list[dict[str, Any]]
    splits: dict[str, str] | None
    funnel: list[dict[str, Any]] = field(default_factory=list)
    excluded: list[dict[str, Any]] = field(default_factory=list)
    checks: list[Check] = field(default_factory=list)

    @property
    def failed(self) -> bool:
        return any(c.level == "fail" for c in self.checks)

    def split_counts(self) -> dict[str, int] | None:
        if self.splits is None:
            return None
        counts = Counter(self.splits.values())
        return {name: counts.get(name, 0) for name in SPLITS}

    def label_mix(self, label_column: str) -> dict[str, dict[str, int]]:
        mix: dict[str, Counter] = defaultdict(Counter)
        for row in self.rows:
            part = self.splits.get(row["rowId"], "all") if self.splits else "all"
            mix[part][str(row.get(label_column))] += 1
        return {part: dict(counts) for part, counts in mix.items()}

    def report(self, label_column: str, *, excluded_limit: int | None = None) -> dict[str, Any]:
        excluded = self.excluded if excluded_limit is None else self.excluded[:excluded_limit]
        return {
            "funnel": self.funnel,
            "excluded": excluded,
            "excludedTotal": len(self.excluded),
            "checks": [c.as_dict() for c in self.checks],
            "splitCounts": self.split_counts(),
            "labelMix": self.label_mix(label_column),
        }


# ── Helpers ──────────────────────────────────────────────────────────────


def _is_blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _as_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


class _Permissive(dict):
    def __missing__(self, key: str) -> str:
        return ""


def template_fields(template: str) -> list[str]:
    """Names a `str.format` template refers to, e.g. {excerpt} -> excerpt."""
    names: list[str] = []
    for _, name, _, _ in string.Formatter().parse(template):
        if name:
            names.append(name.split(".", 1)[0].split("[", 1)[0])
    return names


def _apply_transform(value: Any, t: Transform) -> tuple[Any, bool]:
    """Returns (new value, keep row)."""
    if t.op == "map":
        key = _as_text(value)
        if key in t.mapping:
            target = t.mapping[key]
            return (target, target is not None)
        if t.unmapped == "drop":
            return (value, False)
        return (value, True)
    if value is None:
        return (None, True)
    text = _as_text(value)
    if t.op == "trim":
        return (text.strip(), True)
    if t.op == "lower":
        return (text.lower(), True)
    if t.op == "upper":
        return (text.upper(), True)
    if t.op == "underscore":
        return (re.sub(r"\s+", "_", text.strip()), True)
    if t.op == "truncate":
        return (text[: t.max_chars], True)
    if t.op == "replace":
        return (text.replace(t.find or "", t.replace_with), True)
    return (value, True)


def _passes(row: dict[str, Any], f: RowFilter) -> bool:
    value = row.get(f.column)
    text = _as_text(value)
    if f.op == "is_filled":
        return not _is_blank(value)
    if f.op == "is_empty":
        return _is_blank(value)
    if f.op in {"in", "not_in"}:
        options = f.value if isinstance(f.value, list) else [f.value]
        hit = text in {_as_text(o) for o in options}
        return hit if f.op == "in" else not hit
    if f.op == "equals":
        return text == _as_text(f.value)
    if f.op == "not_equals":
        return text != _as_text(f.value)
    if f.op == "contains":
        return _as_text(f.value).lower() in text.lower()
    if f.op == "not_contains":
        return _as_text(f.value).lower() not in text.lower()
    if f.op == "min_length":
        return len(text) >= int(f.value or 0)
    if f.op == "max_length":
        return len(text) <= int(f.value or 0)
    return True


def _filter_reason(f: RowFilter) -> str:
    value = f.value
    if isinstance(value, list):
        value = ", ".join(_as_text(v) for v in value)
    words = {
        "equals": "is not",
        "not_equals": "is",
        "in": "is not one of",
        "not_in": "is one of",
        "contains": "does not contain",
        "not_contains": "contains",
        "min_length": "is shorter than",
        "max_length": "is longer than",
        "is_filled": "is empty",
        "is_empty": "is filled",
    }
    tail = "" if f.op in {"is_filled", "is_empty"} else f" {value}"
    return f"{f.column} {words[f.op]}{tail}"


_WS = re.compile(r"\s+")


def _normalise(text: str) -> str:
    return _WS.sub(" ", text.lower()).strip()


def _shingles(text: str) -> set[int]:
    """Word trigrams as crc32 ints. Deterministic across processes,
    unlike Python's salted `hash()`."""
    words = _normalise(text).split(" ")
    if len(words) < 3:
        return {zlib.crc32(" ".join(words).encode())}
    return {
        zlib.crc32(" ".join(words[i : i + 3]).encode())
        for i in range(len(words) - 2)
    }


def _jaccard(a: set[int], b: set[int]) -> float:
    if not a and not b:
        return 1.0
    inter = len(a & b)
    return inter / (len(a) + len(b) - inter)


# Candidate pairs for near-duplicate search come from an inverted index
# over a deterministic quarter of each row's shingles. Rows that are
# truly near-identical share most shingles, so they share sampled ones;
# the similarity itself is then computed exactly. Shingles common to many
# rows (boilerplate) are left out of the index, so cost stays near-linear.
_SAMPLE_MOD = 4
_MAX_POSTING = 200


def _dedup(
    rows: list[dict[str, Any]],
    cfg: Dedup,
    column: str,
    rationale: str | None,
    excluded: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    if cfg.mode == "off":
        return rows

    def has_rationale(row: dict[str, Any]) -> bool:
        return bool(rationale) and not _is_blank(row.get(rationale))

    kept: list[dict[str, Any] | None] = []
    if cfg.mode == "exact":
        first: dict[str, int] = {}
        for row in rows:
            key = _normalise(_as_text(row.get(column)))
            if key in first:
                idx = first[key]
                holder = kept[idx]
                assert holder is not None
                if cfg.keep == "with_rationale" and has_rationale(row) and not has_rationale(holder):
                    kept[idx] = row
                    excluded.append(_ex(holder, "dedup", f"identical to {row['rowId']}"))
                else:
                    excluded.append(_ex(row, "dedup", f"identical to {holder['rowId']}"))
                continue
            first[key] = len(kept)
            kept.append(row)
        return [r for r in kept if r is not None]

    sets: list[set[int]] = []
    index: dict[int, list[int]] = defaultdict(list)
    for row in rows:
        sh = _shingles(_as_text(row.get(column)))
        sampled = [s for s in sh if s % _SAMPLE_MOD == 0] or sorted(sh)[:1]
        candidates: set[int] = set()
        for s in sampled:
            posting = index.get(s)
            if posting and len(posting) <= _MAX_POSTING:
                candidates.update(posting)
        best, best_sim = None, 0.0
        for c in sorted(candidates):
            if kept[c] is None:
                continue
            sim = _jaccard(sh, sets[c])
            if sim > best_sim:
                best, best_sim = c, sim
        if best is not None and best_sim >= cfg.threshold:
            holder = kept[best]
            assert holder is not None
            label = "identical" if best_sim >= 0.999 else f"near-identical ({best_sim:.2f})"
            if cfg.keep == "with_rationale" and has_rationale(row) and not has_rationale(holder):
                kept[best] = row
                sets[best] = sh
                excluded.append(_ex(holder, "dedup", f"{label} to {row['rowId']}"))
            else:
                excluded.append(_ex(row, "dedup", f"{label} to {holder['rowId']}"))
            continue
        pos = len(kept)
        kept.append(row)
        sets.append(sh)
        for s in sampled:
            index[s].append(pos)
    return [r for r in kept if r is not None]


def _ex(row: dict[str, Any], stage: str, reason: str) -> dict[str, Any]:
    return {"rowId": row.get("rowId"), "stage": stage, "reason": reason}


def _targets(n: int, cfg: SplitConfig) -> tuple[int, int]:
    """Rows wanted in (test, validation) out of n."""
    n_test = round(n * cfg.test)
    n_val = round(n * cfg.validation)
    if cfg.validation > 0 and n_val == 0 and n - n_test >= 2:
        n_val = 1
    if cfg.test > 0 and n_test == 0 and n - n_val >= 2:
        n_test = 1
    return n_test, n_val


def _split_rows(
    rows: list[dict[str, Any]],
    cfg: SplitConfig,
    label_column: str,
    keep_test: set[str],
    checks: list[Check],
) -> dict[str, str]:
    splits: dict[str, str] = {}
    forced: dict[str, str] = {}
    for row in rows:
        rid = row["rowId"]
        if row.get("origin") == REVIEWED_RUN_ORIGIN:
            forced[rid] = "train"
        elif rid in keep_test:
            forced[rid] = "test"

    if cfg.strategy == "column":
        aliases = {
            "train": "train", "training": "train",
            "val": "validation", "valid": "validation",
            "validation": "validation", "dev": "validation",
            "test": "test", "holdout": "test",
        }
        bad = 0
        for row in rows:
            rid = row["rowId"]
            value = aliases.get(_as_text(row.get(cfg.split_column or "")).strip().lower())
            if rid in forced:
                splits[rid] = forced[rid]
            elif value is None:
                bad += 1
                splits[rid] = "train"
            else:
                splits[rid] = value
        if bad:
            checks.append(Check(
                "fail",
                f"{bad} row(s) have no train / validation / test value in "
                f"column {cfg.split_column!r}.",
            ))
        return splits

    rng = random.Random(cfg.seed)
    n = len(rows)
    n_test, n_val = _targets(n, cfg)

    if cfg.strategy == "group":
        groups: dict[str, list[str]] = defaultdict(list)
        for row in rows:
            key = _as_text(row.get(cfg.group_column or "")).strip()
            groups[key or f"\0{row['rowId']}"].append(row["rowId"])
        free: list[str] = []
        counts = Counter()
        for key in sorted(groups):
            members = groups[key]
            pinned = {forced[m] for m in members if m in forced}
            if pinned:
                # A group with a pinned row goes where the row must go, so
                # one issuer's rows never straddle train and test. Test
                # wins over train: leaking into test is the worse error.
                side = "test" if "test" in pinned else "train"
                for m in members:
                    splits[m] = side
                counts[side] += len(members)
            else:
                free.append(key)
        rng.shuffle(free)
        for key in free:
            members = groups[key]
            if counts["test"] < n_test:
                side = "test"
            elif counts["validation"] < n_val:
                side = "validation"
            else:
                side = "train"
            for m in members:
                splits[m] = side
            counts[side] += len(members)
        return splits

    if cfg.strategy == "stratified":
        by_label: dict[str, list[str]] = defaultdict(list)
        for row in rows:
            by_label[_as_text(row.get(label_column))].append(row["rowId"])
        for label in sorted(by_label):
            ids = by_label[label]
            sub = SplitConfig(
                train=cfg.train, validation=cfg.validation, test=cfg.test, seed=cfg.seed
            )
            lt, lv = _targets(len(ids), sub)
            _assign(ids, forced, lt, lv, rng, splits)
        return splits

    _assign([r["rowId"] for r in rows], forced, n_test, n_val, rng, splits)
    return splits


def _assign(
    ids: list[str],
    forced: dict[str, str],
    n_test: int,
    n_val: int,
    rng: random.Random,
    splits: dict[str, str],
) -> None:
    free = []
    pinned_test = 0
    for rid in ids:
        if rid in forced:
            splits[rid] = forced[rid]
            pinned_test += forced[rid] == "test"
        else:
            free.append(rid)
    free = sorted(free)
    rng.shuffle(free)
    want_test = max(0, n_test - pinned_test)
    for i, rid in enumerate(free):
        if i < want_test:
            splits[rid] = "test"
        elif i < want_test + n_val:
            splits[rid] = "validation"
        else:
            splits[rid] = "train"


# ── Apply ────────────────────────────────────────────────────────────────


def apply_recipe(
    source_rows: list[dict[str, Any]],
    recipe: Recipe,
    task: Task | None,
    *,
    keep_test: set[str] | None = None,
) -> RecipeResult:
    """Run every stage of the recipe over the source rows."""
    roles = recipe.roles
    excluded: list[dict[str, Any]] = []
    checks: list[Check] = []
    funnel: list[dict[str, Any]] = [
        {"stage": "source", "label": "Read from source", "rows": len(source_rows)}
    ]

    # Transforms, computed columns and row ids.
    staged: list[dict[str, Any]] = []
    seen_ids: Counter = Counter()
    duplicate_ids = 0
    for index, source in enumerate(source_rows):
        row = dict(source)
        keep = True
        reason = ""
        for t in recipe.transforms:
            new, ok = _apply_transform(row.get(t.column), t)
            row[t.column] = new
            if not ok:
                keep = False
                reason = (
                    f"{t.column} value {_as_text(source.get(t.column))!r} is mapped to drop"
                    if t.op == "map" and _as_text(source.get(t.column)) in t.mapping
                    else f"{t.column} value {_as_text(source.get(t.column))!r} is not in the value map"
                )
                break
        for c in recipe.computed:
            row[c.name] = c.template.format_map(
                _Permissive({k: _as_text(v) for k, v in row.items()})
            )
        if roles.row_id:
            base_id = _as_text(source.get(roles.row_id)).strip()
        else:
            base_id = _as_text(source.get("rowId")).strip()
        base_id = base_id or f"r{index + 1:05d}"
        seen_ids[base_id] += 1
        rid = base_id if seen_ids[base_id] == 1 else f"{base_id}~{seen_ids[base_id]}"
        if seen_ids[base_id] > 1:
            duplicate_ids += 1
        row["rowId"] = rid
        for col in roles.drop:
            if col != "rowId":
                row.pop(col, None)
        if not keep:
            excluded.append(_ex(row, "mapping", reason))
            continue
        staged.append(row)
    if duplicate_ids:
        checks.append(Check(
            "warn",
            f"{duplicate_ids} row id(s) were repeated and got a ~N suffix.",
        ))

    # Labels.
    allowed: set[str] | None = None
    if task is not None and task.kind == "classifier" and task.labels:
        allowed = {l.strip() for l in task.labels if l and l.strip()}
    labelled: list[dict[str, Any]] = []
    for row in staged:
        value = row.get(roles.label)
        if _is_blank(value):
            excluded.append(_ex(row, "labels", f"no value in label column {roles.label!r}"))
            continue
        if allowed is not None:
            text = _as_text(value).strip()
            if text not in allowed:
                excluded.append(_ex(row, "labels", f"label {text!r} is not one of the task's labels"))
                continue
            row[roles.label] = text
        labelled.append(row)
    funnel.append({"stage": "labels", "label": "With a usable label", "rows": len(labelled)})

    # Filters.
    kept: list[dict[str, Any]] = []
    for row in labelled:
        failed = next((f for f in recipe.filters if not _passes(row, f)), None)
        if failed is not None:
            excluded.append(_ex(row, "filter", _filter_reason(failed)))
            continue
        kept.append(row)
    funnel.append({"stage": "filter", "label": "Pass the filters", "rows": len(kept)})

    # Dedup.
    deduped = _dedup(
        kept, recipe.dedup, recipe.dedup.column or roles.text, roles.rationale, excluded
    )
    funnel.append({"stage": "dedup", "label": "After dedup", "rows": len(deduped)})

    # Sample.
    sampled = deduped
    s = recipe.sample
    if s.mode == "random" and s.n is not None and s.n < len(deduped):
        rng = random.Random(s.seed)
        chosen = set(rng.sample(range(len(deduped)), s.n))
        sampled = [r for i, r in enumerate(deduped) if i in chosen]
    elif s.mode == "per_label" and s.n is not None:
        rng = random.Random(s.seed)
        by_label: dict[str, list[int]] = defaultdict(list)
        for i, r in enumerate(deduped):
            by_label[_as_text(r.get(roles.label))].append(i)
        chosen = set()
        for label in sorted(by_label):
            idx = by_label[label]
            chosen.update(idx if len(idx) <= s.n else rng.sample(idx, s.n))
        sampled = [r for i, r in enumerate(deduped) if i in chosen]
    if len(sampled) < len(deduped):
        sampled_ids = {r["rowId"] for r in sampled}
        for r in deduped:
            if r["rowId"] not in sampled_ids:
                excluded.append(_ex(r, "sample", "not drawn by the seeded sample"))
    funnel.append({"stage": "sample", "label": "Sampled", "rows": len(sampled)})

    # Split.
    splits: dict[str, str] | None = None
    if recipe.split is not None and sampled:
        splits = _split_rows(sampled, recipe.split, roles.label, keep_test or set(), checks)

    result = RecipeResult(rows=sampled, splits=splits, funnel=funnel, excluded=excluded, checks=checks)
    _checks(result, recipe, task)
    return result


def _checks(result: RecipeResult, recipe: Recipe, task: Task | None) -> None:
    roles = recipe.roles
    checks = result.checks
    rows = result.rows
    if not rows:
        checks.append(Check("fail", "No rows are left after the recipe."))
        return
    columns: set[str] = set()
    for r in rows:
        columns.update(r.keys())

    if roles.text not in columns:
        checks.append(Check("fail", f"Text column {roles.text!r} is not in the rows."))
    if task is not None and task.prompt_template:
        missing = sorted(
            {
                n for n in template_fields(task.prompt_template)
                if n not in ("document", "labels", "label_definitions") and n not in columns
            }
        )
        if missing:
            # Fine-tuning fills these from the text column (see
            # finetune_executor._prompt_inputs); say so, so nobody wonders
            # where {clauses} comes from.
            checks.append(Check(
                "pass",
                "The task's prompt variable(s) " + ", ".join(f"{{{m}}}" for m in missing)
                + f" are filled from the text column {roles.text!r}.",
            ))
        else:
            checks.append(Check("pass", "Every prompt variable maps to a column."))
    if task is not None and task.kind == "classifier" and task.labels:
        checks.append(Check("pass", "All labels are in the task's label set."))
    if roles.rationale:
        filled = sum(1 for r in rows if not _is_blank(r.get(roles.rationale)))
        if filled == 0:
            checks.append(Check(
                "warn", f"Rationale column {roles.rationale!r} is empty in every row."
            ))
        elif filled < len(rows):
            checks.append(Check(
                "warn",
                f"{filled * 100 // len(rows)}% of rows have a rationale; "
                "the rest train on the label alone.",
            ))

    cfg = recipe.split
    if cfg is not None and result.splits is not None:
        counts = result.split_counts() or {}
        if cfg.strategy != "column" and cfg.validation > 0 and counts.get("validation", 0) == 0:
            checks.append(Check("fail", "Too few rows to set aside a validation set."))
        if cfg.strategy == "group":
            seen: dict[str, str] = {}
            straddle = 0
            for r in rows:
                key = _as_text(r.get(cfg.group_column or "")).strip()
                if not key:
                    continue
                side = result.splits[r["rowId"]]
                if seen.setdefault(key, side) != side:
                    straddle += 1
            if straddle:
                checks.append(Check(
                    "warn", f"{straddle} row(s) share a {cfg.group_column} with rows in another part."
                ))
            else:
                checks.append(Check(
                    "pass", f"No {cfg.group_column} appears in more than one part."
                ))
        if task is not None and task.kind == "classifier" and counts.get("validation"):
            mix = result.label_mix(roles.label)
            val = mix.get("validation", {})
            absent = sorted(
                l for l in {_as_text(r.get(roles.label)) for r in rows} if not val.get(l)
            )
            if absent:
                checks.append(Check(
                    "warn", "No validation rows for label(s): " + ", ".join(absent) + "."
                ))
