"""Score a fetched document for MREL relevance.

Two modes, in order of preference:

  1. A relevance adapter trained on the reviewer's own accept/reject
     history (see FEEDBACK_DATASET_ID). This is the loop closing: the
     analyst's verdicts become the classifier that pre-sorts the next
     crawl's queue.
  2. The scope taxonomy below, used until such an adapter exists.

The taxonomy is deliberately explicit rather than a bag of keywords,
because "why was this excluded?" is a question a regulatory user has to
be able to answer. Each document gets an instrument class (Tier 2,
Senior Non-Preferred, …), an out-of-scope class where one applies
(covered bond, securitisation), and a document kind (final terms,
transaction document, presentation). The score follows from those, and
the reasoning names them.

Scope note: MREL counts own funds and eligible liabilities — CET1, AT1,
Tier 2, senior non-preferred, and qualifying senior preferred. Covered
bonds are secured and exempt from bail-in under BRRD Article 44(2)(b),
so a covered bond programme and its transaction documents are out of
scope no matter how much prospectus vocabulary they contain.

The score only orders the review queue and decides what falls below a
source's relevance floor. Nothing is admitted to a dataset without a
human approving it.
"""
from __future__ import annotations

import io
import re
from dataclasses import dataclass, field

from app.models.adapter import Adapter
from app.models.task import Task

_SNIPPET_CHARS = 1500
# Pages read for scoring. Front matter carries the document type and the
# instrument class; reading a 400-page prospectus in full to sort a queue
# is wasteful.
_PAGES_TO_READ = 6

# Evidence weights by where a term appears. A covered bond programme says
# so in its filename and title; a senior prospectus may mention covered
# bonds once in a comparison table, and that shouldn't disqualify it.
_W_FILENAME = 6
_W_TITLE = 4
_W_BODY = 1
# Per-class ceiling so one repeated word can't dominate the arithmetic.
_MAX_CLASS_WEIGHT = 14

# ---- MREL-eligible instrument classes (in scope) --------------------------

_IN_SCOPE: dict[str, str] = {
    "Additional Tier 1": (
        r"additional tier ?1|\bat1\b|\bat 1\b|tier ?1 capital notes|"
        r"contingent convertible|perpetual .{0,40}capital"
    ),
    "Tier 2": (
        r"\btier ?2\b|\btier ?ii\b|\bt2 notes\b|subordinated notes|"
        r"subordinated debt|subordinated bonds|dated subordinated"
    ),
    "Senior Non-Preferred": r"senior non[\s-]?preferred|non[\s-]?preferred senior|\bsnp\b",
    "Senior Preferred": r"senior preferred|preferred senior|senior unsecured",
    "Own funds / eligible liabilities": (
        r"\bmrel\b|minimum requirement for own funds|eligible liabilities|"
        r"\btlac\b|own funds instruments|loss absorb|bail[\s-]?in|"
        r"write[\s-]?down and conversion|point of non[\s-]?viability|\bponv\b|"
        r"contractual recognition of bail"
    ),
}

# ---- Out-of-scope instrument classes --------------------------------------

_OUT_OF_SCOPE: dict[str, str] = {
    "Covered bond": (
        r"covered bond|\bsbcb\b|pfandbrief|obligations fonci|c[ée]dulas|"
        r"cover pool|cover asset|covered bond company|conditional pass[\s-]?through|"
        r"soft bullet|asset monitor|\bcbc\b|guarantee support agreement"
    ),
    "Securitisation": (
        r"securitisation|securitization|\brmbs\b|\bcmbs\b|asset[\s-]?backed|"
        r"mortgage[\s-]?backed|true sale|originator"
    ),
    "Deposits": r"deposit guarantee scheme|depositogarantiestelsel",
}

# ---- Document kinds -------------------------------------------------------
# Ordered: the first match wins, so the most specific patterns come first.

_PROSPECTUS_KINDS: list[tuple[str, str, float]] = [
    ("Final terms", r"final terms|pricing supplement", 0.72),
    # Before "Base prospectus": a supplement names the document it amends,
    # so the broader pattern would otherwise swallow it.
    (
        "Supplement",
        r"supplement to the (base )?prospectus|supplement to the registration|"
        r"supplement to the securities note",
        0.62,
    ),
    ("Base prospectus", r"base prospectus|offering circular|information memorandum", 0.74),
    ("Securities note", r"securities note", 0.70),
    ("Registration document", r"registration document", 0.58),
    ("Prospectus", r"\bprospectus\b", 0.66),
]

_EXCLUDED_KINDS: list[tuple[str, str, float]] = [
    (
        "Transaction document",
        r"agency agreement|trust deed|master definitions|servicing agreement|"
        r"administration agreement|asset monitoring agreement|account agreement|"
        r"pledge agreement|parallel debt|management agreement|appointment letter|"
        r"swap (undertaking|agreement)|stipulation letter|security trustee|"
        r"guarantee support|receivables pledge|incorporated terms",
        0.03,
    ),
    (
        "Constitutional document",
        r"deed of incorporation|articles of association|statuten",
        0.02,
    ),
    (
        "Presentation",
        r"investor presentation|debt presentation|roadshow|\bpresentation\b|deck",
        0.03,
    ),
    (
        "Periodic report",
        r"annual report|half[\s-]?year|interim report|quarterly report|"
        r"integrated annual|pillar 3|sustainability report|impact report|"
        r"remuneration report|factsheet|fact sheet",
        0.03,
    ),
    ("Key information document", r"key information document|\bkid\b|priips", 0.04),
    (
        "Governance record",
        r"\bminutes\b|notulen|general meeting|\begm\b|\bagm\b|\bdrhm\b|"
        r"convocation|voting results|depositary receipt holders",
        0.03,
    ),
    (
        "Marketing material",
        r"brochure|newsletter|leaflet|customer information",
        0.03,
    ),
]

# A prospectus-family document that never names an MREL instrument is
# usually an equity/DR listing prospectus, or a document merely citing
# one. Not disqualifying — a human may still want it — but it shouldn't
# outrank a securities note that names Tier 2 on its first page.
_NO_INSTRUMENT_PENALTY = 0.18
# Body-only classification is weaker evidence than the document's own
# name, so it is capped: EGM minutes that mention "base prospectus" must
# not score like a base prospectus.
_BODY_KIND_CAP = 0.45
_BODY_FRONT_MATTER_CHARS = 800

# A prospectus-family document this short is almost certainly a notice —
# but only for kinds that are long by nature. Final terms run to a dozen
# pages and a supplement can be three; penalising them for length would
# push down exactly the documents an MREL analyst most wants.
_MIN_PLAUSIBLE_PAGES = 12
_LENGTH_MEANINGFUL_KINDS = frozenset(
    {"Base prospectus", "Prospectus", "Securities note", "Registration document"}
)


@dataclass
class ExtractedText:
    title: str
    text: str
    page_count: int | None
    error: str | None = None

    @property
    def snippet(self) -> str:
        return self.text[:_SNIPPET_CHARS]


@dataclass
class Score:
    value: float
    reasoning: str
    scored_by: str
    instrument_classes: list[str] = field(default_factory=list)


def extract_pdf_text(content: bytes) -> ExtractedText:
    """Read the title and opening pages out of a PDF.

    Never raises: a PDF the parser chokes on still deserves a place in
    the queue (with the failure recorded), because a human can open it.
    """
    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(content))
        page_count = len(reader.pages)
        title = ""
        try:
            meta = reader.metadata
            if meta and meta.title:
                title = str(meta.title).strip()
        except Exception:
            title = ""
        parts: list[str] = []
        for page in reader.pages[:_PAGES_TO_READ]:
            try:
                parts.append(page.extract_text() or "")
            except Exception:
                continue
        text = re.sub(r"\n{3,}", "\n\n", "\n".join(parts)).strip()
        return ExtractedText(title=title, text=text, page_count=page_count)
    except Exception as exc:
        return ExtractedText(
            title="",
            text="",
            page_count=None,
            error=f"Could not parse PDF: {exc}",
        )


def _normalise(text: str) -> str:
    """Lowercase and turn URL/filename separators into spaces.

    Without this, "tier-2-investor-presentation.pdf" never matches
    "investor presentation" and a slide deck scores like a prospectus.
    """
    lowered = (text or "").lower()
    return re.sub(r"[\s\-_/\\.,()\[\]]+", " ", lowered).strip()


def _weigh(patterns: dict[str, str], parts: dict[str, str]) -> dict[str, int]:
    """Weighted evidence per class, by where the match was found."""
    weights = {"filename": _W_FILENAME, "title": _W_TITLE, "body": _W_BODY}
    found: dict[str, int] = {}
    for label, pattern in patterns.items():
        total = 0
        for where, haystack in parts.items():
            if not haystack:
                continue
            hits = len(re.findall(pattern, haystack))
            total += hits * weights[where]
        if total:
            found[label] = min(total, _MAX_CLASS_WEIGHT)
    return found


def _detect_kind(parts: dict[str, str]) -> tuple[str, float, bool]:
    """Identify the document kind. Returns (label, base score, in_family).

    Excluded kinds are checked first and only against filename/title: a
    base prospectus routinely *references* its agency agreement, but the
    document sitting in front of you is named for what it is.
    """
    naming = f"{parts.get('filename', '')} {parts.get('title', '')}".strip()
    for label, pattern, base in _EXCLUDED_KINDS:
        if re.search(pattern, naming):
            return label, base, False

    for label, pattern, base in _PROSPECTUS_KINDS:
        if re.search(pattern, naming):
            return label, base, True

    # Nothing in the name — fall back to the opening pages, but demand
    # real evidence: a document that *is* a prospectus says so in its
    # front matter or repeatedly, while one that merely cites another
    # document mentions it once, in passing.
    body = parts.get("body", "")
    front = body[:_BODY_FRONT_MATTER_CHARS]
    for label, pattern, base in _EXCLUDED_KINDS:
        if re.search(pattern, body):
            return label, base, False
    for label, pattern, base in _PROSPECTUS_KINDS:
        hits = len(re.findall(pattern, body))
        if re.search(pattern, front) or hits >= 3:
            return label, min(base, _BODY_KIND_CAP), True

    return "Unclassified", 0.18, False


def assess(
    *, url: str, filename: str, extracted: ExtractedText
) -> Score:
    """Classify a document against the MREL scope taxonomy."""
    parts = {
        "filename": _normalise(f"{filename} {url}"),
        "title": _normalise(extracted.title),
        "body": _normalise(extracted.text),
    }

    in_scope = _weigh(_IN_SCOPE, parts)
    out_scope = _weigh(_OUT_OF_SCOPE, parts)
    kind, score, in_family = _detect_kind(parts)

    in_weight = sum(in_scope.values())
    out_weight = sum(out_scope.values())

    notes: list[str] = [f"{kind}."]

    # Out-of-scope instruments disqualify when the evidence clearly
    # dominates. A passing mention in a comparison table does not.
    disqualified = out_weight >= 6 and out_weight > 2 * in_weight
    ambiguous = out_weight >= 6 and not disqualified

    if in_family:
        score += min(0.10, 0.035 * len(in_scope))
        if (
            kind in _LENGTH_MEANINGFUL_KINDS
            and extracted.page_count is not None
            and extracted.page_count < _MIN_PLAUSIBLE_PAGES
        ):
            score -= 0.12
            notes.append(f"only {extracted.page_count} pages")

    if disqualified:
        score = min(score, 0.06)
        notes.append(
            f"out of MREL scope — {', '.join(sorted(out_scope))} "
            "(secured/exempt from bail-in)"
        )
    elif ambiguous:
        score = min(score, 0.38)
        notes.append(
            f"mentions {', '.join(sorted(out_scope))} alongside "
            f"{', '.join(sorted(in_scope)) or 'no clear MREL instrument'} — needs a look"
        )
    elif in_scope:
        notes.append("MREL instruments: " + ", ".join(sorted(in_scope)))
    elif in_family:
        score -= _NO_INSTRUMENT_PENALTY
        notes.append("no MREL instrument class identified in the opening pages")

    if extracted.error:
        score -= 0.05
        notes.append("text could not be extracted")

    score = max(0.0, min(1.0, score))
    return Score(
        value=round(score, 3),
        reasoning=" ".join(notes),
        scored_by="scope-taxonomy",
        instrument_classes=(
            sorted(in_scope) if not disqualified else sorted(out_scope)
        ),
    )


def _adapter_score(
    *,
    url: str,
    filename: str,
    extracted: ExtractedText,
    adapter: Adapter,
    task: Task | None,
) -> Score | None:
    """Ask the trained relevance classifier. None if it can't answer.

    Falling back rather than failing matters here: a crawl shouldn't die
    because an adapter was deleted or its weights moved.
    """
    template = (task.prompt_template if task else "") or (
        "Is the following document a debt securities prospectus or offering "
        "document relevant to bank resolution (MREL/AT1/Tier 2)? "
        "Answer 'relevant' or 'not_relevant'.\n\n{document}"
    )
    document = (
        f"URL: {url}\nFilename: {filename}\nTitle: {extracted.title or '(none)'}\n"
        f"Pages: {extracted.page_count or 'unknown'}\n\n{extracted.snippet}"
    )
    try:
        prompt = template.replace("{document}", document).replace(
            "{clause}", document
        )
    except Exception:
        prompt = document

    try:
        from app.services import hf_inference

        result = hf_inference.generate(
            prompt=prompt,
            base_model=adapter.base_model,
            weights_path=adapter.weights_path or "",
        )
    except Exception as exc:
        return Score(
            value=0.0,
            reasoning=f"Relevance adapter failed to load ({exc}).",
            scored_by="scope-taxonomy",
        )

    if getattr(result, "error", None) or not getattr(result, "response", ""):
        return None

    answer = str(result.response).strip().lower()
    if "not_relevant" in answer or "not relevant" in answer:
        value = 0.15
    elif "relevant" in answer:
        value = 0.85
    else:
        return None

    return Score(
        value=value,
        reasoning=(
            f"Relevance classifier {adapter.id} v{adapter.version} answered "
            f"'{answer[:80]}'."
        ),
        scored_by=f"{adapter.id} v{adapter.version}",
    )


def score_candidate(
    *,
    url: str,
    filename: str,
    content: bytes,
    adapter: Adapter | None = None,
    task: Task | None = None,
) -> tuple[ExtractedText, Score]:
    """Extract what a reviewer would want to see, then score it.

    Returns the extraction alongside the score so the queue can show the
    same evidence the score was formed from — a score a reviewer can't
    check is worse than no score.
    """
    extracted = extract_pdf_text(content)
    taxonomy = assess(url=url, filename=filename, extracted=extracted)

    if adapter is not None and adapter.weights_path:
        model_score = _adapter_score(
            url=url,
            filename=filename,
            extracted=extracted,
            adapter=adapter,
            task=task,
        )
        if model_score is not None:
            # Keep the taxonomy's rationale visible next to the model's —
            # a reviewer auditing a bad queue needs both.
            model_score.reasoning = f"{model_score.reasoning} ({taxonomy.reasoning})"
            model_score.instrument_classes = taxonomy.instrument_classes
            return extracted, model_score

    return extracted, taxonomy
