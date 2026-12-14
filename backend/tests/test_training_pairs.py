"""What a labelled document turns into before it reaches a trainer.

A clause-extraction dataset arrives as one row per document: the whole
prospectus in, every clause found in it out. Trained on that shape
directly, nothing is learned — the prompt fills the sequence budget and
the completion, which is the label, is truncated off the end. These
tests pin the windowing that turns one labelled document into excerpt
pairs shaped the way the executor actually asks at inference.

Pure functions over dicts: no database, no model, no tokeniser.
"""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app.models.dataset import Dataset
from app.models.task import Task
from app.services.finetune_executor import (
    _GENERATOR_PAIR_CHARS,
    _GENERATOR_WINDOW_CHARS,
    _NO_CLAUSES_COMPLETION,
    materialise,
)

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)

# Filler that contains no clause text, used to pad a document out past the
# window threshold so the windowing path engages.
FILLER = (
    "The Issuer may from time to time publish supplemental information "
    "concerning the Programme in accordance with applicable law. "
)


def _clause_task() -> Task:
    return Task(
        id="clause_extractor",
        name="Prospectus Clause Extractor",
        description="",
        promptTemplate=(
            "Extract the clauses from the following document excerpt.\n\n"
            "{document_text}\n\nRelevant clauses:"
        ),
        expectedOutput="Bulleted list of clause references.",
        nodeGroup="ai",
        defaultBaseModel="llama3.1:8b",
        kind="generator",
        labels=[],
        builtin=True,
        createdAt=NOW,
        updatedAt=NOW,
    )


def _dataset(rows: list[dict]) -> Dataset:
    return Dataset(
        id="ds_test",
        name="Test clause dataset",
        taskType="clause_extractor",
        sourceType="external",
        summary="",
        rowCount=len(rows),
        rows=rows,
        labelColumn="formatted_clauses",
        textColumn="document_text",
        rationaleColumn="rationale",
        createdAt=NOW,
    )


def _document(spans: list[str], pad: int = 8) -> str:
    """A document with `spans` embedded in filler, in order."""
    parts: list[str] = []
    for span in spans:
        parts.append(FILLER * pad)
        parts.append(span)
    parts.append(FILLER * pad)
    return "\n".join(parts)


def _clause_line(label: str, page: int, text: str) -> str:
    return f'- [{label}] page {page}: "{text}"'


SUBORDINATION = (
    "The Notes constitute direct, unsecured and subordinated obligations "
    "of the Issuer ranking pari passu among themselves."
)
MATURITY = "The Notes mature on 30 November 2031."
GOVERNING_LAW = "These Notes are governed by English law."


def test_long_document_becomes_several_excerpt_pairs() -> None:
    """One labelled document, many pairs — the whole point of windowing."""
    document = _document([SUBORDINATION, MATURITY, GOVERNING_LAW], pad=40)
    assert len(document) > _GENERATOR_WINDOW_CHARS, "fixture must be windowed"
    dataset = _dataset(
        [
            {
                "rowId": "ll_doc_1",
                "document_text": document,
                "formatted_clauses": "\n".join(
                    [
                        _clause_line("subordinated", 3, SUBORDINATION),
                        _clause_line("maturity", 4, MATURITY),
                        _clause_line("governing_law", 9, GOVERNING_LAW),
                    ]
                ),
            }
        ]
    )

    mat = materialise(dataset, _clause_task())

    assert mat.exploded_rows == 1
    assert mat.unlocatable_clauses == 0
    assert len(mat.pairs) > 1
    # Each pair's row id traces back to the document it came from, so a
    # bad pair can be followed back to its source row.
    assert all(p.row_id and p.row_id.startswith("ll_doc_1#") for p in mat.pairs)


def test_every_clause_appears_in_its_own_excerpt() -> None:
    """A completion may only quote text the prompt actually contains.

    This is the invariant that makes the training set honest: a pair whose
    completion cites a clause absent from its excerpt is teaching the
    model to invent one.
    """
    document = _document([SUBORDINATION, MATURITY, GOVERNING_LAW], pad=40)
    dataset = _dataset(
        [
            {
                "rowId": "ll_doc_1",
                "document_text": document,
                "formatted_clauses": "\n".join(
                    [
                        _clause_line("subordinated", 3, SUBORDINATION),
                        _clause_line("maturity", 4, MATURITY),
                        _clause_line("governing_law", 9, GOVERNING_LAW),
                    ]
                ),
            }
        ]
    )

    for pair in materialise(dataset, _clause_task()).pairs:
        if pair.completion == _NO_CLAUSES_COMPLETION:
            continue
        for line in pair.completion.splitlines():
            quoted = line[line.find('"') + 1 : line.rfind('"')]
            assert quoted in pair.prompt, (
                f"completion quotes a clause missing from its excerpt: "
                f"{quoted[:60]!r}"
            )


def test_all_three_clauses_survive_the_split() -> None:
    """Windowing must not lose a label on the way through."""
    document = _document([SUBORDINATION, MATURITY, GOVERNING_LAW], pad=40)
    dataset = _dataset(
        [
            {
                "rowId": "ll_doc_1",
                "document_text": document,
                "formatted_clauses": "\n".join(
                    [
                        _clause_line("subordinated", 3, SUBORDINATION),
                        _clause_line("maturity", 4, MATURITY),
                        _clause_line("governing_law", 9, GOVERNING_LAW),
                    ]
                ),
            }
        ]
    )

    pairs = materialise(dataset, _clause_task()).pairs
    all_completions = "\n".join(p.completion for p in pairs)
    for span in (SUBORDINATION, MATURITY, GOVERNING_LAW):
        assert span in all_completions


def test_no_clause_windows_are_included_as_negatives() -> None:
    """Most chunks of a prospectus hold nothing; the model has to learn to
    say so rather than produce a clause for every excerpt."""
    document = _document([SUBORDINATION], pad=120)
    dataset = _dataset(
        [
            {
                "rowId": "ll_doc_1",
                "document_text": document,
                "formatted_clauses": _clause_line("subordinated", 3, SUBORDINATION),
            }
        ]
    )

    mat = materialise(dataset, _clause_task())

    assert mat.negative_windows > 0
    negatives = [p for p in mat.pairs if p.completion == _NO_CLAUSES_COMPLETION]
    assert negatives, "expected at least one no-clause pair"
    for pair in negatives:
        assert SUBORDINATION not in pair.prompt


def test_clause_spanning_a_line_break_is_still_located() -> None:
    """The clause list stores each span flattened to one line while the
    document keeps its newlines, so locating a span can't be a plain
    substring search."""
    wrapped = SUBORDINATION.replace(" ranking", "\n    ranking")
    document = _document([wrapped], pad=40)
    dataset = _dataset(
        [
            {
                "rowId": "ll_doc_1",
                "document_text": document,
                "formatted_clauses": _clause_line("subordinated", 3, SUBORDINATION),
            }
        ]
    )

    mat = materialise(dataset, _clause_task())

    assert mat.unlocatable_clauses == 0
    assert mat.exploded_rows == 1


def test_clause_absent_from_the_document_is_reported_not_guessed() -> None:
    """A truncated export — clauses that aren't in the document text it
    shipped — must surface as a skipped row, not as a pair built from an
    arbitrary excerpt."""
    document = FILLER * 60  # long enough to window, contains no clause
    dataset = _dataset(
        [
            {
                "rowId": "ll_doc_1",
                "document_text": document,
                "formatted_clauses": _clause_line("subordinated", 3, SUBORDINATION),
            }
        ]
    )

    mat = materialise(dataset, _clause_task())

    assert mat.pairs == []
    assert mat.unlocatable_clauses == 1
    assert mat.skipped_missing_label == 1
    assert "not found in the document text" in mat.summary()


def test_short_document_is_left_as_a_single_pair() -> None:
    """Below the window threshold there is nothing to split."""
    dataset = _dataset(
        [
            {
                "rowId": "ll_doc_1",
                "document_text": f"§3 Status: {SUBORDINATION}",
                "formatted_clauses": _clause_line("subordinated", 3, SUBORDINATION),
            }
        ]
    )

    mat = materialise(dataset, _clause_task())

    assert len(mat.pairs) == 1
    assert mat.exploded_rows == 0
    assert mat.pairs[0].row_id == "ll_doc_1"


def test_classifier_rows_are_untouched_by_windowing() -> None:
    """Windowing is generator-only; a classifier's label is a label."""
    task = Task(
        id="mrel_classifier",
        name="MREL Eligibility Classifier",
        description="",
        promptTemplate="Classify:\n\n{excerpt}",
        expectedOutput="eligible | not_eligible",
        nodeGroup="ai",
        defaultBaseModel="llama3.1:8b",
        kind="classifier",
        labels=["eligible", "not_eligible"],
        builtin=True,
        createdAt=NOW,
        updatedAt=NOW,
    )
    long_excerpt = FILLER * 60
    dataset = Dataset(
        id="ds_clf",
        name="Classifier dataset",
        taskType="mrel_classifier",
        sourceType="external",
        summary="",
        rowCount=1,
        rows=[
            {
                "rowId": "r1",
                "excerpt": long_excerpt,
                "label": "eligible",
                "rationale": "Subordinated and over one year to maturity.",
            }
        ],
        labelColumn="label",
        textColumn="excerpt",
        rationaleColumn="rationale",
        createdAt=NOW,
    )

    mat = materialise(dataset, task)

    assert mat.exploded_rows == 0
    assert len(mat.pairs) == 1
    assert mat.pairs[0].completion.startswith("eligible — ")


def test_grouping_counts_the_clause_list_against_the_budget() -> None:
    """A window quotes its clauses in full, so several long clauses cost
    twice their length. Budgeting on the excerpt alone pushed pairs past
    the tokeniser's limit, where the completion is what gets cut."""
    # Three clauses long enough that quoting all three would blow the
    # budget, placed close enough together to be grouped on proximity.
    long_clauses = [
        f"Clause {n}. " + ("The Issuer undertakes to maintain the Programme. " * 50)
        for n in range(3)
    ]
    document = _document(long_clauses, pad=2)
    dataset = _dataset(
        [
            {
                "rowId": "ll_doc_1",
                "document_text": document,
                "formatted_clauses": "\n".join(
                    _clause_line("clause", n, c) for n, c in enumerate(long_clauses)
                ),
            }
        ]
    )

    mat = materialise(dataset, _clause_task())

    assert mat.unlocatable_clauses == 0
    for pair in mat.pairs:
        size = len(pair.prompt) + len(pair.completion)
        # A single clause bigger than the budget can't be split further;
        # anything built from more than one must respect it.
        if len(pair.completion.splitlines()) > 1:
            assert size <= _GENERATOR_PAIR_CHARS + len(
                _clause_task().prompt_template
            ), f"grouped pair is {size} chars, over the pair budget"


@pytest.mark.parametrize("pad", [40, 80, 160])
def test_windowing_is_deterministic(pad: int) -> None:
    """Same dataset in, same training set out — a run has to be
    reproducible from its dataset alone."""
    document = _document([SUBORDINATION, MATURITY], pad=pad)
    dataset = _dataset(
        [
            {
                "rowId": "ll_doc_1",
                "document_text": document,
                "formatted_clauses": "\n".join(
                    [
                        _clause_line("subordinated", 3, SUBORDINATION),
                        _clause_line("maturity", 4, MATURITY),
                    ]
                ),
            }
        ]
    )
    task = _clause_task()

    first = materialise(dataset, task).pairs
    second = materialise(dataset, task).pairs

    assert [(p.row_id, p.prompt, p.completion) for p in first] == [
        (p.row_id, p.prompt, p.completion) for p in second
    ]
