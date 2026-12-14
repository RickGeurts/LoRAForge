"""Deterministic prospectus clause extractor.

Splits a prospectus into citable clauses and classifies each by keyword.
Output is structured (section id, type, page, text) so downstream nodes
can audit which clause drove a decision — the free-form LLM output it
replaces was not source-anchored.

Hybrid by design: deterministic split + keyword classify is fast,
reproducible, and citable. The AI classifier downstream still assesses
eligibility per clause — only the *extraction* step is taken out of the
LLM's hands.

**Two document conventions.** Marked-up samples use explicit `§4.2
Title:` markers. Real prospectuses never do: a securities note is a run
of ALL-CAPS part headings (`TERMS AND CONDITIONS OF THE NOTES`) with
numbered conditions beneath them (`2. Status of the Senior Preferred
Notes`), printed page numbers on their own lines, and a table of
contents that looks like headings but is not. Both conventions produce
the same `Clause`; `scheme` records which was recognised, because the
citation an analyst needs differs (`§4.2` vs `Condition 2, p. 90`).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, replace

# ---------------------------------------------------------------------
# Marked-up convention: "§4.2 Subordination: <body>"
# ---------------------------------------------------------------------

_MARKER_PATTERN = re.compile(
    r"§\s*(?P<section>\d+(?:\.\d+)*)\s+(?P<title>[^:\n]+?):\s*(?P<body>.+?)"
    r"(?=\n§\s*\d+(?:\.\d+)*\s+[^:\n]+?:|\Z)",
    re.DOTALL,
)

# ---------------------------------------------------------------------
# Real-prospectus convention
# ---------------------------------------------------------------------

# A printed page number alone on its line. pypdf emits these because the
# page furniture is part of the page text; they are also the only way to
# cite a page, so they are collected rather than discarded.
_PAGE_MARKER = re.compile(r"^\s*(\d{1,3})\s*$")

# "2. Status of the Senior Preferred Notes" — a numbered condition. The
# title must start with a capital and stay on one line; bodies start on
# the next line.
_NUMBERED_HEADING = re.compile(r"^\s*(\d{1,2})\s*\.?\s+([A-Z][^\n]{2,79}?)\s*$")

# Dotted leaders mark a table-of-contents row, which otherwise looks
# exactly like the heading it points at.
_LEADERS = re.compile(r"\.{4,}")

# The part that holds the contractual terms. "TERMS AND CONDITIONS OF THE
# OFFER" in the Final Terms template is a different thing and must not
# match.
_TERMS_PART = re.compile(r"TERMS\s+AND\s+CONDITIONS\s+OF\s+THE\s+NOTES?\b")

# A clause body shorter than this is a cross-reference or a stray line,
# not a contractual term.
_MIN_BODY_CHARS = 80
# Above this, a body is too broad to type by keyword: Condition 6
# (Interest) of the fixture runs to 43,000 characters and mentions
# subordination, redemption and write-down in passing. Such a clause is
# typed from its heading or not at all — a keyword hit somewhere in nine
# pages of text is not what the clause is about.
_MAX_BODY_CHARS_FOR_KEYWORDS = 2_000


# Keyword -> clause type, first match wins, so order is precedence.
# Matched on word boundaries: "subordinated" must not fire on
# "unsubordinated", which is the opposite claim and the single most
# consequential distinction in an MREL assessment.
_TYPE_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "subordination",
        (
            "subordinated", "subordination", "junior to", "senior non-preferred",
            "non-preferred", "snp", "at1", "additional tier 1", "tier 2",
        ),
    ),
    (
        "write_down",
        (
            "write down", "write-down", "written down", "bail-in", "bail in",
            "point of non-viability", "non-viability", "statutory loss absorption",
            "conversion into equity",
        ),
    ),
    ("set_off", ("set-off", "set off", "netting")),
    (
        "status",
        ("status", "mrel eligible liabilities", "eligible liabilities", "own funds"),
    ),
    (
        "security",
        ("unsecured", "secured", "cover pool", "covered bond", "collateral"),
    ),
    (
        "ranking",
        ("pari passu", "rank pari", "ranks senior", "ranks junior", "ranking", "rank"),
    ),
    ("maturity", ("mature", "matures", "maturity", "due", "extendible maturity")),
    (
        "call_option",
        (
            "redemption", "redeem", "redeemed", "call option", "regulatory event",
            "capital event", "reset date", "purchase",
        ),
    ),
    ("events_of_default", ("event of default", "events of default", "default")),
    ("taxation", ("taxation", "withholding", "gross-up", "additional amounts")),
    ("interest", ("interest", "rate of interest", "fixed rate", "floating rate")),
    ("payments", ("payments", "paying agent", "payment date")),
    (
        "governing_law",
        (
            "governing law", "dutch law", "english law", "luxembourg law",
            "german law", "french law", "irish law", "jurisdiction",
        ),
    ),
    (
        "issuer",
        ("resolution entity", "issuer is", "wholly-owned subsidiary", "substitution of the issuer"),
    ),
    ("form", ("denomination", "title", "global note", "definitive note")),
)

_KEYWORD_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (
        clause_type,
        re.compile(
            "|".join(rf"\b{re.escape(k)}\b" for k in keywords), re.IGNORECASE
        ),
    )
    for clause_type, keywords in _TYPE_KEYWORDS
)


@dataclass(frozen=True)
class Clause:
    section: str
    title: str
    type: str
    text: str
    source_file: str | None = None
    # Printed page the clause starts on, when the document prints page
    # numbers. None rather than a guess: a wrong page in a citation sends
    # a reviewer to the wrong clause.
    page: int | None = None
    # The ALL-CAPS part the clause sits under, e.g. "TERMS AND CONDITIONS
    # OF THE NOTES". None for marked-up samples, which have no parts.
    part: str | None = None
    # Which convention produced this clause: "marker" (§4.2) or
    # "condition" (numbered condition in a real prospectus).
    scheme: str = "marker"
    # Every type the clause touches, not just the one it is headed by.
    # `type` says what the clause *is* (from its heading); `tags` say what
    # it *contains*. A condition headed "Status of the Senior Preferred
    # Notes" is a status clause whose substance is subordination and
    # ranking, and an MREL assessment needs both facts.
    tags: tuple[str, ...] = ()
    # Character offsets of the clause (heading included) in the text it
    # was extracted from. Lets a reviewer's document pane highlight the
    # exact span the step produced instead of searching for it.
    start: int | None = None
    end: int | None = None

    def with_source(self, filename: str | None) -> "Clause":
        """Same clause, attributed to the file it came from."""
        return replace(self, source_file=filename or None)

    @property
    def label(self) -> str:
        """How this clause is cited, in the document's own idiom."""
        if self.scheme == "condition":
            return f"Condition {self.section} ({self.title})"
        return f"§{self.section} {self.title}"

    def as_dict(self) -> dict[str, str | int | None]:
        return {
            "section": (
                f"Condition {self.section}"
                if self.scheme == "condition"
                else f"§{self.section}"
            ),
            "title": self.title,
            "type": self.type,
            "text": self.text,
            "sourceFile": self.source_file,
            "page": self.page,
            "part": self.part,
            "scheme": self.scheme,
            "tags": ", ".join(self.tags),
            "start": self.start,
            "end": self.end,
        }

    def source_anchor(self) -> str:
        """The citation that goes in a run's `sources`.

        Carries everything a reviewer needs to reach the clause: the file,
        the clause as the document numbers it, and the printed page.
        """
        parts = [self.source_file] if self.source_file else []
        parts.append(self.label)
        anchor = " ".join(parts)
        if self.page is not None:
            return f"{anchor}, p. {self.page}"
        return anchor


def _tags(text: str, title: str) -> tuple[str, ...]:
    """Every clause type present in the heading and the clause's opening.

    Only the opening of a long body is read: a condition states its
    substance up front, and scanning nine pages of operational mechanics
    would tag every clause with every type.
    """
    haystack = f"{title}\n{(text or '')[:_MAX_BODY_CHARS_FOR_KEYWORDS]}"
    return tuple(
        clause_type
        for clause_type, pattern in _KEYWORD_PATTERNS
        if pattern.search(haystack)
    )


def _classify(text: str, title: str) -> str:
    """Type the clause, letting its title outrank its body.

    A condition headed "Status of the Senior Preferred Notes" is a status
    clause even though its body is thick with "unsecured" and "pari
    passu"; classifying on the body alone buried the heading's plain
    statement of what the clause is for. The body is consulted only when
    it is short enough to be about one thing — in a marked-up sample it
    always is, in a real condition it often is not.
    """
    haystacks = [title]
    if text and len(text) <= _MAX_BODY_CHARS_FOR_KEYWORDS:
        haystacks.append(text)
    for haystack in haystacks:
        if not haystack:
            continue
        for clause_type, pattern in _KEYWORD_PATTERNS:
            if pattern.search(haystack):
                return clause_type
    return "other"


# ---------------------------------------------------------------------
# Line scanning
# ---------------------------------------------------------------------


@dataclass(frozen=True)
class _Line:
    text: str
    start: int
    end: int


def _scan_lines(text: str) -> list[_Line]:
    lines: list[_Line] = []
    offset = 0
    for raw in text.split("\n"):
        lines.append(_Line(text=raw, start=offset, end=offset + len(raw)))
        offset += len(raw) + 1
    return lines


def _longest_rising_run(values: list[int]) -> list[int]:
    """Indices of the longest strictly increasing subsequence.

    Page numbers rise through a document, but not every page yields one:
    extraction misses some, and a cover or divider prints none. A rule
    that demanded consecutive numbers threw away every marker after the
    first gap, which cost page citations on exactly the documents that
    need them most. A rule that merely demanded "larger than the last"
    would instead swallow a stray figure from a table and then reject the
    real pages that followed it.

    Taking the longest consistent run resolves both: a lone 200 sitting
    between pages 90 and 91 is dropped, because keeping it would mean
    discarding the forty markers after it, while a genuine jump from 4 to
    73 is kept, because nothing is lost by keeping it.
    """
    if not values:
        return []
    # Patience sorting: tails[k] is the index of the smallest tail of any
    # rising run of length k + 1.
    tails: list[int] = []
    previous: list[int] = [-1] * len(values)
    for i, value in enumerate(values):
        lo, hi = 0, len(tails)
        while lo < hi:
            mid = (lo + hi) // 2
            if values[tails[mid]] < value:
                lo = mid + 1
            else:
                hi = mid
        previous[i] = tails[lo - 1] if lo > 0 else -1
        if lo == len(tails):
            tails.append(i)
        else:
            tails[lo] = i
    run: list[int] = []
    cursor = tails[-1]
    while cursor != -1:
        run.append(cursor)
        cursor = previous[cursor]
    return list(reversed(run))


def _page_map(lines: list[_Line]) -> list[tuple[int, int]]:
    """Offsets where each printed page begins, as (offset, page number).

    Calibrated against the fixture's own table of contents: it places the
    terms and conditions on printed page 73, and the marker `73` sits
    immediately *before* that heading — so the marker numbers the content
    that follows it, and a clause's page is the last marker at or before
    its start.
    """
    candidates: list[tuple[int, int]] = []
    for line in lines:
        match = _PAGE_MARKER.match(line.text)
        if match is None:
            continue
        candidates.append((line.start, int(match.group(1))))
    keep = _longest_rising_run([value for _, value in candidates])
    return [candidates[i] for i in keep]


def _page_at(page_map: list[tuple[int, int]], offset: int) -> int | None:
    page: int | None = None
    for mark_offset, value in page_map:
        if mark_offset > offset:
            break
        page = value
    return page


def _is_caps_heading(text: str) -> bool:
    """An ALL-CAPS part heading alone on its line."""
    stripped = text.strip()
    if len(stripped) < 10 or _LEADERS.search(stripped):
        return False
    letters = [c for c in stripped if c.isalpha()]
    if len(letters) < 8:
        return False
    if any(c.islower() for c in letters):
        return False
    # A heading is words, not a reference number or an amount.
    return bool(re.match(r"^[A-Z]", stripped))


@dataclass(frozen=True)
class _Part:
    title: str
    body_start: int
    body_end: int


def _parts(lines: list[_Line], text_len: int) -> list[_Part]:
    heads = [line for line in lines if _is_caps_heading(line.text)]
    parts: list[_Part] = []
    for index, head in enumerate(heads):
        end = heads[index + 1].start if index + 1 < len(heads) else text_len
        parts.append(
            _Part(title=head.text.strip(), body_start=head.end, body_end=end)
        )
    return parts


def _terms_part(parts: list[_Part]) -> _Part | None:
    """The last part whose heading names the notes' terms and conditions.

    Last, not first: the heading appears once in the table of contents
    region and once over the terms themselves, and only the second is
    followed by the conditions. TOC rows with dotted leaders are already
    excluded, but a leaderless contents entry would still land first.
    """
    matches = [p for p in parts if _TERMS_PART.search(p.title)]
    if not matches:
        return None
    return max(matches, key=lambda p: p.body_end - p.body_start)


def _strip_page_markers(body: str, page_map: list[tuple[int, int]]) -> str:
    """Drop page furniture from a clause body.

    Only lines that are exactly a number already recognised as a page
    marker are removed, so numeric content inside a clause survives.
    """
    known = {value for _, value in page_map}
    kept: list[str] = []
    for line in body.split("\n"):
        match = _PAGE_MARKER.match(line)
        if match is not None and int(match.group(1)) in known:
            continue
        kept.append(line)
    return "\n".join(kept)


def _sequential_run(
    candidates: list[tuple[int, str, _Line]],
) -> list[tuple[int, str, _Line]]:
    """Keep only headings that continue a 1, 2, 3 … run.

    Real conditions are numbered consecutively. Prose that happens to open
    with a number ("2 Notes only, a CRD IV Capital Event …") does not
    continue the run, so requiring the sequence is what separates the
    conditions from everything else numbered in a prospectus.
    """
    run: list[tuple[int, str, _Line]] = []
    expected = 1
    for number, title, line in candidates:
        if number == expected:
            run.append((number, title, line))
            expected += 1
    return run


def _numbered_clauses(
    text: str,
    lines: list[_Line],
    page_map: list[tuple[int, int]],
    part: _Part | None,
) -> list[Clause]:
    lo = part.body_start if part else 0
    hi = part.body_end if part else len(text)

    candidates: list[tuple[int, str, _Line]] = []
    for line in lines:
        if line.start < lo or line.start >= hi:
            continue
        if _LEADERS.search(line.text):
            continue
        match = _NUMBERED_HEADING.match(line.text)
        if match is None:
            continue
        title = match.group(2).strip().rstrip(".,;:")
        if not title or title.isupper() and len(title) > 60:
            continue
        candidates.append((int(match.group(1)), title, line))

    headings = _sequential_run(candidates)
    if len(headings) < 2:
        return []

    clauses: list[Clause] = []
    for index, (number, title, line) in enumerate(headings):
        body_end = headings[index + 1][2].start if index + 1 < len(headings) else hi
        raw_body = text[line.end : body_end]
        body = " ".join(_strip_page_markers(raw_body, page_map).split())
        if len(body) < _MIN_BODY_CHARS:
            continue
        clauses.append(
            Clause(
                section=str(number),
                title=title,
                type=_classify(body, title),
                tags=_tags(body, title),
                text=body,
                page=_page_at(page_map, line.start),
                part=part.title if part else None,
                scheme="condition",
                start=line.start,
                end=body_end,
            )
        )
    return clauses


def _marker_clauses(text: str) -> list[Clause]:
    out: list[Clause] = []
    for match in _MARKER_PATTERN.finditer(text):
        body = " ".join(match.group("body").split())
        title = match.group("title").strip()
        out.append(
            Clause(
                section=match.group("section").strip(),
                title=title,
                type=_classify(body, title),
                tags=_tags(body, title),
                text=body,
                scheme="marker",
                start=match.start(),
                end=match.end(),
            )
        )
    return out


def extract_clauses(prospectus_text: str) -> list[Clause]:
    """Return clauses in document order; empty when nothing is recognised.

    Marked-up `§` samples take precedence, since a document that uses
    them says exactly where its clauses are. Otherwise the real-prospectus
    reader runs: prefer the numbered conditions under the terms and
    conditions part, and fall back to the document's numbered headings
    when there is no such part.
    """
    if not prospectus_text:
        return []

    markers = _marker_clauses(prospectus_text)
    if markers:
        return markers

    lines = _scan_lines(prospectus_text)
    page_map = _page_map(lines)
    parts = _parts(lines, len(prospectus_text))
    terms = _terms_part(parts)

    clauses = _numbered_clauses(prospectus_text, lines, page_map, terms)
    if not clauses and terms is not None:
        # The part was found but held no conditions — read the whole
        # document rather than reporting nothing.
        clauses = _numbered_clauses(prospectus_text, lines, page_map, None)
    return clauses


def render_for_prompt(clauses: list[Clause]) -> str:
    """One clause per line, formatted for an AI classifier prompt."""

    def _line(c: Clause) -> str:
        prefix = f"{c.source_file} " if c.source_file else ""
        page = f" (p. {c.page})" if c.page is not None else ""
        extra = [t for t in c.tags if t != c.type]
        types = c.type + (f"; also {', '.join(extra)}" if extra else "")
        return f"- {prefix}{c.label}{page} [{types}]: {c.text}"

    return "\n".join(_line(c) for c in clauses)


def summary_line(clauses: list[Clause]) -> str:
    """One-line human summary for the run trace."""
    if not clauses:
        return (
            "No clauses recognised — the document has neither § markers nor "
            "numbered conditions."
        )
    by_type: dict[str, list[str]] = {}
    for c in clauses:
        key = (
            f"§{c.section}" if c.scheme == "marker" else f"Condition {c.section}"
        )
        by_type.setdefault(c.type, []).append(key)
    parts = [f"{t} ({', '.join(sections)})" for t, sections in by_type.items()]
    where = ""
    if clauses[0].part:
        where = f" under “{clauses[0].part}”"
    pages = [c.page for c in clauses if c.page is not None]
    span = f", pp. {min(pages)}–{max(pages)}" if pages else ""
    return (
        f"Extracted {len(clauses)} clauses{where}{span}: " + "; ".join(parts) + "."
    )
