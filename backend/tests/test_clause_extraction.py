"""Clause extraction against a real prospectus, not a marked-up sample.

The extractor used to recognise only `§4.2 Title:` markers, which no bank
publishes. On the fixture — a real Van Lanschot Kempen securities note —
it found nothing, and the MREL classifier downstream was handed an empty
`Clauses:` block and asked for a verdict anyway. These tests hold the
reader to the shape real documents actually have.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from app.services import clause_extractor as ce
from app.services.clause_extractor import Clause

SAMPLE_DIR = Path(__file__).resolve().parent.parent / "data" / "sample-documents"

# A securities note in miniature: numbered conditions under an ALL-CAPS
# part heading, a contents page that mimics those headings, printed page
# numbers on their own lines, and other parts that are also numbered.
REAL_STYLE = """Securities Note dated 13 May 2026

CONTENTS

RISK FACTORS ...................................................................... 12
TERMS AND CONDITIONS OF THE NOTES ................................................. 73

4

RISK FACTORS

1. Risks applicable to all Notes

The Notes may not be a suitable investment for all investors and holders
may lose some or all of their investment in the event of resolution.

2. Risks applicable to Subordinated Notes

Subordinated Notes rank behind senior creditors and may be written down
before any senior liability is affected by the resolution authority.

73

TERMS AND CONDITIONS OF THE NOTES

1. Form, Denomination and Title

The Notes are in bearer form, serially numbered, in the Specified
Denomination stated in the applicable Final Terms, and title passes by
delivery of the relevant Global Note.

2. Status of the Senior Preferred Notes

The Senior Preferred Notes constitute unsecured and unsubordinated
obligations of the Issuer and rank pari passu without any preference
among themselves. Any right of set-off or netting by the holders shall
be excluded where the Notes qualify as MREL Eligible Liabilities.

74

3. Status of the Subordinated Notes

The Subordinated Notes constitute subordinated obligations of the Issuer
and rank junior to all unsubordinated claims, and may be written down at
the point of non-viability under the Applicable Banking Regulations.

4. Governing Law and Submission to Jurisdiction

The Notes and any non-contractual obligations arising out of them are
governed by, and shall be construed in accordance with, Dutch law.

75

USE OF PROCEEDS

The net proceeds from each issue of Notes will be applied by the Issuer
for its general corporate purposes, which may include regulatory capital.
"""


@pytest.fixture(scope="module")
def prospectus_text() -> str:
    """Text of the real prospectus fixture, as the loader extracts it."""
    from app.services import document_loader

    pdfs = sorted(SAMPLE_DIR.glob("*.pdf")) if SAMPLE_DIR.is_dir() else []
    if not pdfs:
        pytest.skip("no real prospectus available in data/sample-documents")
    return document_loader.load_document(str(SAMPLE_DIR), pdfs[0].name).text


# --------------------------------------------------------------------
# The real document
# --------------------------------------------------------------------


def test_the_real_prospectus_yields_its_conditions(prospectus_text: str) -> None:
    clauses = ce.extract_clauses(prospectus_text)
    assert len(clauses) >= 15, "a securities note's terms run to ~19 conditions"
    assert all(c.scheme == "condition" for c in clauses)
    # Numbered consecutively from 1, in document order.
    assert [c.section for c in clauses[:4]] == ["1", "2", "3", "4"]
    assert all(c.text for c in clauses)


def test_conditions_are_read_from_the_terms_and_conditions_part(
    prospectus_text: str,
) -> None:
    """Not from the risk factors or the Final Terms form, which are also numbered."""
    clauses = ce.extract_clauses(prospectus_text)
    parts = {c.part for c in clauses}
    assert parts == {"TERMS AND CONDITIONS OF THE NOTES"}
    titles = " | ".join(c.title for c in clauses)
    assert "Risks applicable" not in titles
    assert "LISTING AND ADMISSION" not in titles


def test_the_status_conditions_are_found(prospectus_text: str) -> None:
    """The clauses an MREL assessment actually turns on."""
    by_title = {c.title.lower(): c for c in ce.extract_clauses(prospectus_text)}
    senior_preferred = next(
        c for t, c in by_title.items() if "status of the senior preferred" in t
    )
    assert senior_preferred.type == "status"
    # What the clause *says*, as distinct from what it is headed:
    assert "ranking" in senior_preferred.tags
    assert "set_off" in senior_preferred.tags
    assert "MREL Eligible Liabilities" in senior_preferred.text

    assert any("subordinated notes" in t for t in by_title)
    assert any("governing law" in t for t in by_title)


def test_page_numbers_are_calibrated_to_the_printed_document(
    prospectus_text: str,
) -> None:
    """The fixture's own table of contents is the ground truth.

    It puts "Terms and Conditions of the Notes" on printed page 73, and
    the page marker sits immediately before the content it numbers — so a
    clause's page is the last marker at or before it. Getting this
    backwards would send a reviewer to the wrong page, which is worse
    than citing none.
    """
    clauses = ce.extract_clauses(prospectus_text)
    pages = [c.page for c in clauses]
    assert all(p is not None for p in pages), "the fixture prints page numbers"
    assert pages == sorted(pages), "pages must not go backwards"
    assert all(73 <= p <= 200 for p in pages if p is not None)
    # And the citation carries the page.
    anchor = clauses[1].source_anchor()
    assert f"p. {clauses[1].page}" in anchor
    assert f"Condition {clauses[1].section}" in anchor


def test_page_furniture_is_not_left_inside_clause_bodies(
    prospectus_text: str,
) -> None:
    """A page number falling mid-clause is layout, not clause text."""
    for clause in ce.extract_clauses(prospectus_text):
        # No bare page number surrounded by spaces in the normalised body.
        assert " 91 " not in f" {clause.text} " or "91" in clause.title


def test_the_classifier_prompt_is_no_longer_empty(prospectus_text: str) -> None:
    """The bug this fixes, stated as the executor sees it.

    `render_for_prompt` feeds `{clauses}` in the MREL task template. On
    this document it used to render to the empty string, so the model was
    asked to classify nothing and replied asking for the excerpts.
    """
    rendered = ce.render_for_prompt(ce.extract_clauses(prospectus_text))
    assert rendered.strip()
    assert "Condition 2" in rendered
    assert "p. " in rendered


def test_the_summary_line_says_what_was_scanned(prospectus_text: str) -> None:
    summary = ce.summary_line(ce.extract_clauses(prospectus_text))
    assert "TERMS AND CONDITIONS OF THE NOTES" in summary
    assert "pp." in summary


# --------------------------------------------------------------------
# Structure recognition, on a document small enough to reason about
# --------------------------------------------------------------------


def test_contents_rows_are_not_mistaken_for_headings() -> None:
    """A contents row looks exactly like the heading it points at."""
    clauses = ce.extract_clauses(REAL_STYLE)
    assert clauses
    assert all("...." not in c.title for c in clauses)
    assert all(not c.title.endswith(("12", "73")) for c in clauses)


def test_other_numbered_parts_are_left_alone() -> None:
    clauses = ce.extract_clauses(REAL_STYLE)
    assert [c.title for c in clauses] == [
        "Form, Denomination and Title",
        "Status of the Senior Preferred Notes",
        "Status of the Subordinated Notes",
        "Governing Law and Submission to Jurisdiction",
    ]


def test_pages_come_from_the_marker_before_the_clause() -> None:
    clauses = {c.section: c for c in ce.extract_clauses(REAL_STYLE)}
    assert clauses["1"].page == 73
    assert clauses["2"].page == 73
    assert clauses["3"].page == 74
    assert clauses["4"].page == 74


def test_numbered_prose_that_breaks_the_sequence_is_rejected() -> None:
    """Consecutive numbering is what separates conditions from prose."""
    document = """TERMS AND CONDITIONS OF THE NOTES

7 Notes only, a CRD IV Capital Event or a Regulatory Event may apply to
the Subordinated Notes as described in the applicable Final Terms below.

1. Status of the Notes

The Notes constitute subordinated obligations of the Issuer and rank
junior to the claims of all unsubordinated creditors of the Issuer.

2. Governing Law

The Notes are governed by Dutch law and the courts of Amsterdam have
exclusive jurisdiction over any dispute arising out of them.
"""
    sections = [c.section for c in ce.extract_clauses(document)]
    assert sections == ["1", "2"]


def test_a_document_with_no_recognisable_structure_yields_nothing() -> None:
    text = "A prospectus with no markers, no parts and no numbered conditions. " * 40
    assert ce.extract_clauses(text) == []
    assert "No clauses recognised" in ce.summary_line([])


def test_a_stray_figure_does_not_derail_the_page_sequence() -> None:
    """A lone figure larger than the current page must not become one."""
    document = """TERMS AND CONDITIONS OF THE NOTES

90

1. Status of the Notes

The Notes rank pari passu among themselves and constitute unsubordinated
obligations of the Issuer in all respects described in the Final Terms.

400

91

2. Governing Law

The Notes are governed by Dutch law and the courts of Amsterdam have
exclusive jurisdiction over any dispute arising out of them.

92

3. Further Issues

The Issuer may from time to time create and issue further notes having
the same terms and conditions as the Notes in all respects.
"""
    clauses = ce.extract_clauses(document)
    # 400 is dropped: keeping it would cost pages 91 and 92.
    assert [c.page for c in clauses] == [90, 91, 92]


def test_a_stray_number_is_not_a_page() -> None:
    """Page numbers climb by one; a lone figure in a table does not."""
    document = """TERMS AND CONDITIONS OF THE NOTES

12

1. Status of the Notes

The aggregate nominal amount outstanding shall not exceed the figure set
out below, and the Notes rank pari passu among themselves in all respects.

5000000

2. Governing Law

The Notes are governed by Dutch law and the courts of Amsterdam have
exclusive jurisdiction over any dispute arising out of them.
"""
    clauses = ce.extract_clauses(document)
    assert [c.page for c in clauses] == [12, 12]


# --------------------------------------------------------------------
# Classification
# --------------------------------------------------------------------


def test_unsubordinated_is_not_read_as_subordinated() -> None:
    """The distinction an MREL assessment rests on.

    Substring matching made "unsubordinated obligations" — the defining
    feature of a senior preferred note — classify as subordination, the
    opposite claim.
    """
    senior = Clause(
        section="2",
        title="Status",
        type="",
        text="The Notes constitute unsecured and unsubordinated obligations.",
    )
    assert ce._classify(senior.text, "") != "subordination"
    assert "subordination" not in ce._tags(senior.text, senior.title)

    subordinated = "The Notes constitute subordinated obligations of the Issuer."
    assert ce._classify(subordinated, "") == "subordination"
    assert "subordination" in ce._tags(subordinated, "Status")


def test_a_clause_is_typed_by_its_heading_and_tagged_by_its_content() -> None:
    clauses = {c.title: c for c in ce.extract_clauses(REAL_STYLE)}
    preferred = clauses["Status of the Senior Preferred Notes"]
    assert preferred.type == "status"
    assert "ranking" in preferred.tags
    assert "subordination" not in preferred.tags, "the clause says unsubordinated"

    subordinated = clauses["Status of the Subordinated Notes"]
    assert subordinated.type == "subordination"
    assert "write_down" in subordinated.tags


def test_a_long_condition_is_not_typed_by_a_passing_keyword() -> None:
    """Nine pages of interest mechanics mention everything once."""
    body = (
        "Interest shall accrue on the Notes as set out below. "
        + "The Calculation Agent shall determine the Rate of Interest. " * 200
        + "In the case of Subordinated Notes a Regulatory Event may apply."
    )
    assert len(body) > 2_000
    assert ce._classify(body, "Interest") == "interest"
    # With no usable heading, an over-long body is not typed at all rather
    # than typed by whichever keyword happens to appear first.
    assert ce._classify(body, "") == "other"


# --------------------------------------------------------------------
# The marked-up convention must keep working
# --------------------------------------------------------------------


def test_marked_up_samples_still_extract() -> None:
    from app.services.seed import _SAMPLE_DOCUMENTS

    for name, text in _SAMPLE_DOCUMENTS.items():
        clauses = ce.extract_clauses(text)
        assert clauses, f"{name} should still yield clauses"
        assert all(c.scheme == "marker" for c in clauses)
        assert all(c.page is None for c in clauses), "samples print no pages"
        assert all(c.source_anchor().startswith("§") for c in clauses)


def test_markers_win_over_heading_detection() -> None:
    """A document that marks its clauses says where they are."""
    document = """TERMS AND CONDITIONS OF THE NOTES

1. Status

§3 Status: The Notes constitute subordinated obligations of the Issuer.

§4.1 Maturity: The Notes mature on 30 November 2031.
"""
    clauses = ce.extract_clauses(document)
    assert [c.section for c in clauses] == ["3", "4.1"]
    assert all(c.scheme == "marker" for c in clauses)


def test_with_source_keeps_everything_the_extractor_worked_out() -> None:
    clause = ce.extract_clauses(REAL_STYLE)[1]
    attributed = clause.with_source("prospectus.pdf")
    assert attributed.source_file == "prospectus.pdf"
    assert attributed.page == clause.page
    assert attributed.tags == clause.tags
    assert attributed.scheme == clause.scheme
    assert attributed.source_anchor().startswith("prospectus.pdf Condition")
