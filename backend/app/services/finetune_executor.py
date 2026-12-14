"""Mock fine-tune executor.

Walks the canonical Dataset → Preprocess → Base Model → LoRA Trainer →
Evaluation pipeline, emits a TraceEntry per stage, and produces an
Adapter row tagged status="trained". Real LoRA training is explicitly
out of scope for the MVP (CLAUDE.md non-goal); this fills in the
audit/governance surfaces with realistic-shaped data.

Determinism: metrics are hashed off (dataset content, dataset_id, base_model,
adapter_name, hyperparams) so the same config always yields the same numbers
— and editing the dataset's rows shifts the metrics, which is what reviewers
actually want to see.
"""
from __future__ import annotations

import hashlib
import json
import uuid
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from app.models.adapter import Adapter, EvaluationMetrics
from app.models.dataset import Dataset
from app.models.finetune import (
    FineTuneHyperparams,
    FineTuneMetrics,
    FineTuneRun,
    FineTuneStep,
    TrainingPair,
)
from app.models.run import TraceEntry
from app.models.task import Task


class _PermissiveInputs(dict):
    """format_map dict that returns "" for missing keys.

    Same shape as in services/executor.py — duplicated here to avoid an
    import cycle and because the two callers are likely to drift over time.
    """

    def __missing__(self, key: str) -> str:  # type: ignore[override]
        return ""


@dataclass
class MaterialisationResult:
    pairs: list[TrainingPair]
    total_rows: int
    skipped_missing_label: int = 0
    skipped_unknown_label: list[str] = None  # type: ignore[assignment]
    # Generator rows that were split into windows, and what came of it.
    exploded_rows: int = 0
    negative_windows: int = 0
    unlocatable_clauses: int = 0

    def __post_init__(self) -> None:
        if self.skipped_unknown_label is None:
            self.skipped_unknown_label = []

    @property
    def skipped(self) -> int:
        return self.skipped_missing_label + len(self.skipped_unknown_label)

    def summary(self) -> str:
        if self.total_rows == 0:
            return "no rows in dataset"
        parts = [f"{len(self.pairs)}/{self.total_rows} pairs accepted"]
        if self.exploded_rows:
            parts.append(
                f"{self.exploded_rows} document(s) split into excerpt windows"
            )
        if self.negative_windows:
            parts.append(f"{self.negative_windows} no-clause window(s)")
        if self.unlocatable_clauses:
            parts.append(
                f"{self.unlocatable_clauses} clause(s) not found in the "
                "document text"
            )
        if self.skipped_missing_label:
            parts.append(f"{self.skipped_missing_label} missing label")
        if self.skipped_unknown_label:
            offenders = ", ".join(sorted(set(self.skipped_unknown_label))[:3])
            parts.append(
                f"{len(self.skipped_unknown_label)} unknown label "
                f"(e.g. {offenders})"
            )
        return "; ".join(parts)


# ── Generator windowing ──────────────────────────────────────────────────
#
# A clause-extraction dataset arrives as one row per labelled document:
# the whole prospectus on the prompt side, every clause found in it on the
# completion side. That shape cannot train anything. A 112k-character
# prompt is truncated to the tokeniser budget long before the completion
# is reached, so the label — the thing being learned — is cut off
# entirely; and one document is one pair, which is no training set.
#
# It also doesn't match inference: executor.py already map-reduces a long
# document, running the prompt against one chunk at a time. So training
# pairs are built the same way the model will be asked at run time —
# an excerpt in, the clauses in that excerpt out.
#
# The window is smaller than the executor's 24k inference chunk because a
# training pair has to fit prompt *and* completion inside the tokeniser's
# max_length. What the model learns is the task shape, not the chunk size.
_GENERATOR_WINDOW_CHARS = 3_000
# Context kept either side of a clause, so the model sees a clause in its
# surroundings rather than pre-trimmed to its own boundaries.
_GENERATOR_WINDOW_CONTEXT = 600
# Ceiling on excerpt + clause list together. The completion quotes the
# clauses in full, so a window holding several long clauses costs twice
# its own length; budgeting on the excerpt alone is what let pairs run
# past the tokeniser's limit and lose their labels to truncation. Sized
# to sit inside real_finetune's generator sequence budget with room for
# the prompt template and the chat markup around it.
_GENERATOR_PAIR_CHARS = 7_000
# Windows containing no clause at all, used as negatives. At inference
# most chunks of a prospectus contain nothing relevant; a model trained
# only on positives learns to invent a clause for every chunk. Capped so
# negatives can't swamp a small positive set.
_GENERATOR_MAX_NEGATIVES = 4
_NO_CLAUSES_COMPLETION = "No relevant clauses in this excerpt."


def _normalise_with_map(text: str) -> tuple[str, list[int]]:
    """Collapse whitespace runs to single spaces, keeping an offset map.

    `index_map[i]` is the offset in the original text of normalised
    character `i`. Needed because the clause list stores each span
    flattened to one line (the renderer does `" ".join(text.split())`),
    while the document keeps its newlines — so a span that crosses a line
    break is not findable in the original text by a plain search.
    """
    out: list[str] = []
    index_map: list[int] = []
    in_space = False
    for i, ch in enumerate(text):
        if ch.isspace():
            if not in_space:
                out.append(" ")
                index_map.append(i)
                in_space = True
            continue
        out.append(ch)
        index_map.append(i)
        in_space = False
    return "".join(out), index_map


def _clause_lines(completion: str) -> list[str]:
    """Split a rendered clause list into its bulleted lines."""
    return [
        line.strip()
        for line in completion.splitlines()
        if line.strip().startswith("-")
    ]


def _quoted_span(line: str) -> str:
    """Pull the quoted span text out of one rendered clause line.

    Lines look like `- [label] page 12: "…span…" (attr=val)`. Attributes
    follow the closing quote, so the span is between the first and last
    double quote. Spans themselves aren't quote-escaped by the renderer;
    taking the outermost pair is the best available reading.
    """
    first = line.find('"')
    last = line.rfind('"')
    if first == -1 or last <= first:
        return ""
    return line[first + 1 : last]


@dataclass
class _LocatedClause:
    line: str
    start: int
    end: int


def _locate_clauses(
    document: str, lines: list[str]
) -> tuple[list[_LocatedClause], int]:
    """Find each clause's span in the document. Returns (located, missed).

    A clause that can't be found is reported rather than guessed at: its
    text didn't come from this document text, which usually means the
    export truncated `documentText`. Attaching it to an arbitrary window
    would teach the model to pull a clause out of an excerpt that doesn't
    contain it.
    """
    norm, index_map = _normalise_with_map(document)
    located: list[_LocatedClause] = []
    missed = 0
    # Search cursor, so repeated identical spans map to successive
    # occurrences instead of all collapsing onto the first.
    cursor = 0
    for line in lines:
        span = " ".join(_quoted_span(line).split())
        if not span:
            missed += 1
            continue
        at = norm.find(span, cursor)
        if at == -1:
            at = norm.find(span)  # retry from the top before giving up
        if at == -1:
            missed += 1
            continue
        end_norm = min(at + len(span), len(index_map)) - 1
        located.append(
            _LocatedClause(
                line=line,
                start=index_map[at],
                end=index_map[end_norm] + 1,
            )
        )
        cursor = at + len(span)
    located.sort(key=lambda c: c.start)
    return located, missed


def _group_into_windows(
    document: str, located: list[_LocatedClause]
) -> list[tuple[int, int, list[str]]]:
    """Group clauses into excerpt windows. Returns (start, end, lines).

    Clauses close together share a window, so the model sees excerpts
    carrying two or three clauses as well as one — at inference a chunk
    may hold any number.
    """
    windows: list[tuple[int, int, list[str]]] = []
    i = 0
    while i < len(located):
        head = located[i]
        start = max(0, head.start - _GENERATOR_WINDOW_CONTEXT)
        # A single clause longer than the window gets a window of its own
        # size: quoting it in the completion while hiding part of it from
        # the prompt would be teaching a hallucination.
        budget = max(_GENERATOR_WINDOW_CHARS, head.end - head.start)
        lines = [head.line]
        completion_chars = len(head.line)
        end = min(len(document), head.end + _GENERATOR_WINDOW_CONTEXT)
        j = i + 1
        while j < len(located):
            nxt = located[j]
            nxt_end = min(len(document), nxt.end + _GENERATOR_WINDOW_CONTEXT)
            if nxt_end - start > budget:
                break
            # The excerpt and the clause list are both in the pair, so both
            # count against the sequence budget.
            if (nxt_end - start) + completion_chars + len(nxt.line) > (
                _GENERATOR_PAIR_CHARS
            ):
                break
            lines.append(nxt.line)
            completion_chars += len(nxt.line)
            end = nxt_end
            j += 1
        windows.append((start, min(end, start + budget), lines))
        i = j
    return windows


def _negative_windows(
    document: str, windows: list[tuple[int, int, list[str]]]
) -> list[tuple[int, int]]:
    """Pick up to _GENERATOR_MAX_NEGATIVES clause-free windows.

    Deterministic: walks the document start to end and takes the first
    gaps wide enough to hold a window, so the same dataset always yields
    the same training set.
    """
    covered = sorted((s, e) for s, e, _ in windows)
    gaps: list[tuple[int, int]] = []
    cursor = 0
    for start, end in covered + [(len(document), len(document))]:
        if start - cursor >= _GENERATOR_WINDOW_CHARS:
            gaps.append((cursor, start))
        cursor = max(cursor, end)
    out: list[tuple[int, int]] = []
    for gap_start, gap_end in gaps:
        if len(out) >= _GENERATOR_MAX_NEGATIVES:
            break
        out.append((gap_start, min(gap_start + _GENERATOR_WINDOW_CHARS, gap_end)))
    return out


def _prompt_inputs(
    template: str, row: dict[str, Any], text: str, task: Task | None = None
) -> _PermissiveInputs:
    """Values for the task's prompt: the row's own fields, and the text
    column for every prompt variable the row doesn't have.

    A task's prompt names its input the way the workflow supplies it at
    run time ({clauses}, {document_text}, ...), while a dataset row names
    it after its source column (excerpt). Left unfilled, that variable
    rendered as an empty string and the model was trained on prompts with
    no input text in them.
    """
    from app.services.dataset_recipe import template_fields

    from app.services.task_contract import prompt_values

    inputs = _PermissiveInputs(row)
    inputs.setdefault("document", text)
    # {labels} / {label_definitions} come from the task, exactly as the
    # workflow fills them at run time, so training and inference prompts
    # match.
    task_values = prompt_values(task)
    for key, value in task_values.items():
        inputs.setdefault(key, value)
    for name in template_fields(template):
        if name not in inputs:
            inputs[name] = text
    return inputs


def materialise(
    dataset: Dataset, task: Task | None
) -> MaterialisationResult:
    """Build (prompt, completion) pairs from a dataset against a task.

    Column-mapping comes from the dataset (label_column, text_column,
    rationale_column). For classifier tasks with a non-empty label set,
    rows whose label isn't in task.labels are skipped and reported.
    """
    rows = dataset.rows
    if task is None or not task.prompt_template:
        return MaterialisationResult(pairs=[], total_rows=len(rows))

    label_col = dataset.label_column or "label"
    text_col = dataset.text_column or "excerpt"
    rationale_col = dataset.rationale_column
    allowed = (
        {l.strip() for l in task.labels if l and l.strip()}
        if task.kind == "classifier" and task.labels
        else None
    )

    out: list[TrainingPair] = []
    skipped_missing = 0
    skipped_unknown: list[str] = []
    exploded_rows = 0
    negative_windows = 0
    unlocatable = 0
    for row in rows:
        label_raw = row.get(label_col)
        if not isinstance(label_raw, str) or not label_raw.strip():
            skipped_missing += 1
            continue
        label = label_raw.strip()
        if allowed is not None and label not in allowed:
            skipped_unknown.append(label)
            continue

        document = str(row.get(text_col) or "")
        row_id = row.get("rowId") if isinstance(row.get("rowId"), str) else None

        # Generator rows whose document outgrows a single window are split
        # into excerpt pairs — see the windowing block above for why.
        if (
            task.kind == "generator"
            and len(document) > _GENERATOR_WINDOW_CHARS
            and _clause_lines(label)
        ):
            window_pairs, missed, negatives = _explode_document_row(
                row=row,
                task=task,
                text_col=text_col,
                document=document,
                clause_list=label,
                row_id=row_id,
            )
            unlocatable += missed
            negative_windows += negatives
            if window_pairs:
                exploded_rows += 1
                out.extend(window_pairs)
            else:
                # Nothing could be located: the row has a clause list that
                # doesn't come from its own document text. Counting it as a
                # skipped row makes the quality gate refuse the run rather
                # than training on whatever else survived.
                skipped_missing += 1
            continue

        format_inputs = _prompt_inputs(task.prompt_template, row, document, task)
        prompt = task.prompt_template.format_map(format_inputs)
        rationale = ""
        if rationale_col:
            rationale_raw = row.get(rationale_col)
            if isinstance(rationale_raw, str):
                rationale = rationale_raw
        completion = f"{label} — {rationale}".rstrip(" —")
        out.append(
            TrainingPair(rowId=row_id, prompt=prompt, completion=completion)
        )
    return MaterialisationResult(
        pairs=out,
        total_rows=len(rows),
        skipped_missing_label=skipped_missing,
        skipped_unknown_label=skipped_unknown,
        exploded_rows=exploded_rows,
        negative_windows=negative_windows,
        unlocatable_clauses=unlocatable,
    )


def _explode_document_row(
    *,
    row: dict[str, Any],
    task: Task,
    text_col: str,
    document: str,
    clause_list: str,
    row_id: str | None,
) -> tuple[list[TrainingPair], int, int]:
    """Split one labelled document into excerpt pairs.

    Returns (pairs, unlocatable_clauses, negative_windows).
    """
    located, missed = _locate_clauses(document, _clause_lines(clause_list))
    if not located:
        return [], missed, 0

    windows = _group_into_windows(document, located)
    pairs: list[TrainingPair] = []
    # A window's completion is exactly the clause lines found inside it.
    # The dataset's rationale column (if any) describes the whole
    # document, so it isn't appended here — the same sentence repeated
    # under every window would be noise, not reasoning.

    def _pair(start: int, end: int, completion: str, suffix: str) -> TrainingPair:
        excerpt = document[start:end]
        format_inputs = _prompt_inputs(task.prompt_template, {**row, text_col: excerpt}, excerpt, task)
        format_inputs["document"] = excerpt
        return TrainingPair(
            rowId=f"{row_id}#{suffix}" if row_id else None,
            prompt=task.prompt_template.format_map(format_inputs),
            completion=completion,
        )

    for n, (start, end, lines) in enumerate(windows):
        pairs.append(_pair(start, end, "\n".join(lines), f"w{n}"))

    negatives = _negative_windows(document, windows)
    for n, (start, end) in enumerate(negatives):
        pairs.append(_pair(start, end, _NO_CLAUSES_COMPLETION, f"n{n}"))

    return pairs, missed, len(negatives)


_SKIP_RATIO_LIMIT = 0.20


def check_materialisation_quality(
    mat: MaterialisationResult, *, limit: float = _SKIP_RATIO_LIMIT
) -> None:
    """Refuse to start training when too many rows would be skipped.

    Catches the case where a classifier's dataset has drifted away from
    the task's declared labels — better to fail loud at kickoff than to
    train on a tiny fraction and report deceptively confident metrics.
    """
    if mat.total_rows == 0:
        return
    ratio = mat.skipped / mat.total_rows
    if ratio <= limit:
        return
    raise ValueError(
        f"Refusing to start: {mat.skipped}/{mat.total_rows} rows "
        f"({ratio:.0%}) would be skipped, above the {limit:.0%} threshold. "
        f"{mat.summary()}. Fix the dataset's column mapping or align label "
        "values with the task's declared label set, then retry."
    )


# Backwards-compatible thin wrapper. The mock execution path here still
# calls this; real_finetune.py now uses materialise() directly.
def _materialise_pairs(
    rows: list[dict[str, Any]], task: Task | None
) -> list[TrainingPair]:
    """Legacy shape — uses the default column convention. Avoid in new code."""
    shim = Dataset(
        id="__shim",
        name="",
        taskType=task.id if task else "other",
        sourceType="mock",
        summary="",
        rowCount=len(rows),
        rows=rows,
        createdAt=datetime.now(timezone.utc),
    )
    return materialise(shim, task).pairs

_STAGE_BASE_MS = 60
_VAL_SPLIT_RATIO = 0.1


def _split_sizes(row_count: int) -> tuple[int, int]:
    """Return (train_size, val_size) for a 90/10 split, val ≥ 1 when rows ≥ 1."""
    if row_count <= 0:
        return 0, 0
    val = max(1, int(row_count * _VAL_SPLIT_RATIO))
    return row_count - val, val


def _label_distribution(rows: list[dict[str, Any]]) -> Counter[str] | None:
    """Count rows by their `label` field. Returns None if no rows have a label."""
    counts: Counter[str] = Counter()
    for r in rows:
        label = r.get("label")
        if isinstance(label, str):
            counts[label] += 1
    return counts if counts else None


def _dataset_fingerprint(dataset: Dataset) -> str:
    """Stable hash over the dataset's row content for the metrics seed."""
    if not dataset.rows:
        return f"empty:{dataset.row_count}"
    payload = json.dumps(dataset.rows, sort_keys=True, default=str).encode()
    return hashlib.sha256(payload).hexdigest()[:16]


@dataclass
class _Stage:
    node_id: str
    node_type: str
    label: str
    summary_template: str


_STAGES: list[_Stage] = [
    _Stage(
        node_id="stage_dataset",
        node_type="dataset_load",
        label="Dataset",
        summary_template="Loaded dataset '{dataset_name}' ({row_count} examples, {source_type}).{label_note}",
    ),
    _Stage(
        node_id="stage_preprocess",
        node_type="preprocess",
        label="Preprocess",
        summary_template="Tokenised {row_count} examples; train/val split {train_size}/{val_size}; max_seq_len 1024.",
    ),
    _Stage(
        node_id="stage_materialise",
        node_type="materialise_pairs",
        label="Materialise prompts",
        summary_template="{pair_summary}",
    ),
    _Stage(
        node_id="stage_base_model",
        node_type="base_model",
        label="Base Model",
        summary_template="Loaded base model {base_model}; froze backbone weights.",
    ),
    _Stage(
        node_id="stage_trainer",
        node_type="lora_trainer",
        label="LoRA Trainer",
        summary_template="Trained {epochs} epochs at lr={learning_rate}, batch={batch_size} (mock).",
    ),
    _Stage(
        node_id="stage_evaluation",
        node_type="evaluation",
        label="Evaluation",
        summary_template="Evaluated on {val_size} validation example(s): accuracy={accuracy:.2f}, f1={f1:.2f}, eval_loss={eval_loss:.3f}.",
    ),
]


def _epoch_curve(
    final: float, *, start: float, epochs: int, digest: bytes, offset: int
) -> list[float]:
    """Smooth exponential approach from start to final over `epochs` steps,
    perturbed deterministically from `digest[offset:]`.
    """
    if epochs <= 0:
        return []
    out: list[float] = []
    for i in range(epochs):
        t = (i + 1) / epochs
        # Exponential approach — typical of training curves.
        base = start + (final - start) * (1 - 2.71828 ** (-3 * t))
        # Small per-epoch wiggle so the curve doesn't look algebraic.
        noise_byte = digest[(offset + i) % len(digest)]
        noise = (noise_byte / 255 - 0.5) * 0.025
        out.append(base + noise)
    # Always pin the last point to the final headline value so the chart
    # matches the metrics card.
    if out:
        out[-1] = final
    return out


def _deterministic_metrics(seed: str, epochs: int) -> FineTuneMetrics:
    digest = hashlib.sha256(seed.encode()).digest()
    # Map first three bytes into plausible final ranges.
    accuracy = 0.78 + (digest[0] / 255) * 0.18  # 0.78–0.96
    f1 = max(0.65, accuracy - 0.04 - (digest[1] / 255) * 0.05)
    eval_loss = 0.18 + (digest[2] / 255) * 0.32  # 0.18–0.50

    accuracy_curve = _epoch_curve(
        accuracy, start=0.5, epochs=epochs, digest=digest, offset=4
    )
    f1_curve = _epoch_curve(
        f1, start=0.45, epochs=epochs, digest=digest, offset=12
    )
    loss_curve = _epoch_curve(
        eval_loss, start=1.5, epochs=epochs, digest=digest, offset=20
    )
    history = [
        FineTuneStep(
            epoch=i + 1,
            accuracy=round(max(0.0, min(1.0, accuracy_curve[i])), 3),
            f1=round(max(0.0, min(1.0, f1_curve[i])), 3),
            evalLoss=round(max(0.0, loss_curve[i]), 3),
        )
        for i in range(epochs)
    ]

    return FineTuneMetrics(
        accuracy=round(accuracy, 3),
        f1=round(f1, 3),
        evalLoss=round(eval_loss, 3),
        notes="Mock run — no real training was performed.",
        history=history,
    )


def execute_finetune(
    *,
    dataset: Dataset,
    base_model: str,
    adapter_name: str,
    hyperparams: FineTuneHyperparams,
    task: Task | None = None,
    started_at: datetime | None = None,
    splits: dict[str, str] | None = None,
) -> tuple[FineTuneRun, Adapter]:
    """Run the mocked fine-tune pipeline. Returns (run, produced_adapter).

    `splits` is the dataset version's row-level split (rowId -> part).
    Given one, the sizes reported are the version's; test rows are held
    out of the pairs the run records as trained on.

    `task` is the Task this dataset trains for. When provided, the executor
    materialises one (prompt, completion) pair per labelled row using the
    task's prompt_template and stashes them on the run for the audit trail.
    """
    started = started_at or datetime.now(timezone.utc)
    seed = "|".join(
        [
            dataset.id,
            _dataset_fingerprint(dataset),
            base_model,
            adapter_name,
            str(hyperparams.epochs),
            f"{hyperparams.learning_rate:.6f}",
            str(hyperparams.batch_size),
        ]
    )
    metrics = _deterministic_metrics(seed, hyperparams.epochs)

    if splits is not None:
        parts = Counter(splits.values())
        train_size, val_size = parts.get("train", 0), parts.get("validation", 0)
    else:
        train_size, val_size = _split_sizes(dataset.row_count)
    label_dist = _label_distribution(dataset.rows)
    label_note = (
        " Labels: " + ", ".join(f"{n} {label}" for label, n in label_dist.most_common())
        if label_dist
        else ""
    )
    mat = materialise(dataset, task)
    check_materialisation_quality(mat)
    training_pairs = mat.pairs
    if splits is not None:
        from app.services.dataset_versions import split_of

        training_pairs = [p for p in training_pairs if split_of(p.row_id, splits) != "test"]
    if training_pairs:
        pair_summary = (
            f"Materialised {len(training_pairs)} pairs from task "
            f"'{task.id if task else '?'}'.prompt_template + dataset rows ("
            + mat.summary()
            + ")."
        )
    elif task is None:
        pair_summary = (
            "No task resolved for this dataset's task type — skipped prompt "
            "materialisation."
        )
    elif not task.prompt_template:
        pair_summary = (
            f"Task '{task.id}' has no prompt template — skipped prompt "
            "materialisation. (Edit the task to add one.)"
        )
    else:
        pair_summary = (
            f"No usable rows ({mat.summary()}) — check dataset column mapping "
            "and that label values match the task's declared labels."
        )

    context = {
        "dataset_name": dataset.name,
        "row_count": dataset.row_count,
        "source_type": dataset.source_type,
        "label_note": label_note,
        "train_size": train_size,
        "val_size": val_size,
        "base_model": base_model,
        "epochs": hyperparams.epochs,
        "learning_rate": hyperparams.learning_rate,
        "batch_size": hyperparams.batch_size,
        "accuracy": metrics.accuracy or 0.0,
        "f1": metrics.f1 or 0.0,
        "eval_loss": metrics.eval_loss or 0.0,
        "pair_summary": pair_summary,
    }

    trace: list[TraceEntry] = []
    cursor = started
    for stage in _STAGES:
        node_started = cursor
        cursor = cursor + timedelta(milliseconds=_STAGE_BASE_MS)
        trace.append(
            TraceEntry(
                nodeId=stage.node_id,
                nodeType=stage.node_type,
                label=stage.label,
                group="finetune",
                status="ok",
                summary=stage.summary_template.format(**context),
                startedAt=node_started,
                finishedAt=cursor,
            )
        )

    adapter_id = f"adp_{uuid.uuid4().hex[:10]}"
    adapter = Adapter(
        id=adapter_id,
        name=adapter_name,
        baseModel=base_model,
        taskType=dataset.task_type,
        version="0.1.0",
        status="trained",
        trainingDataSummary=(
            f"{dataset.row_count} examples from '{dataset.name}' ({dataset.source_type})."
            + (
                " Label distribution: "
                + ", ".join(f"{n} {label}" for label, n in label_dist.most_common())
                + "."
                if label_dist
                else ""
            )
        ),
        evaluationMetrics=EvaluationMetrics(
            accuracy=metrics.accuracy,
            f1=metrics.f1,
            notes=metrics.notes,
        ),
        createdAt=cursor,
    )

    run = FineTuneRun(
        id=f"ft_{uuid.uuid4().hex[:12]}",
        datasetId=dataset.id,
        baseModel=base_model,
        adapterName=adapter_name,
        taskType=dataset.task_type,
        hyperparams=hyperparams,
        status="completed",
        metrics=metrics,
        producedAdapterId=adapter_id,
        trace=trace,
        trainingPairs=training_pairs,
        startedAt=started,
        finishedAt=cursor,
    )
    return run, adapter
