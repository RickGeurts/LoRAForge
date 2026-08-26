"""Score a fetched document for prospectus relevance.

Two modes, in order of preference:

  1. A relevance adapter trained on the reviewer's own accept/reject
     history (see FEEDBACK_DATASET_ID). This is the loop closing: the
     analyst's verdicts become the classifier that pre-sorts the next
     crawl's queue.
  2. Keyword/shape heuristics, used until such an adapter exists.

The score only orders the review queue. It never admits a document to a
dataset on its own — that remains a human decision.
"""
from __future__ import annotations

import io
import re
from dataclasses import dataclass

from app.models.adapter import Adapter
from app.models.task import Task

# Phrases that genuinely indicate a debt prospectus / offering document.
_POSITIVE_TERMS: dict[str, float] = {
    "prospectus": 0.28,
    "base prospectus": 0.32,
    "offering circular": 0.30,
    "offering memorandum": 0.26,
    "information memorandum": 0.22,
    "final terms": 0.22,
    "terms and conditions of the notes": 0.26,
    "subordinated notes": 0.20,
    "additional tier 1": 0.24,
    "tier 2": 0.16,
    "mrel": 0.24,
    "minimum requirement for own funds": 0.28,
    "eligible liabilities": 0.24,
    "bail-in": 0.18,
    "resolution authority": 0.16,
    "issuer": 0.08,
    "denomination": 0.08,
    "ranking": 0.08,
}

# Documents that surface on the same pages but aren't prospectuses.
_NEGATIVE_TERMS: dict[str, float] = {
    "annual report": 0.24,
    "interim report": 0.20,
    "quarterly report": 0.20,
    "investor presentation": 0.30,
    "press release": 0.26,
    "fact sheet": 0.22,
    "factsheet": 0.22,
    "sustainability report": 0.24,
    "remuneration report": 0.22,
    "pillar 3": 0.16,
    "key information document": 0.18,
}

# A base prospectus is a long document; a two-page notice almost never is.
_MIN_PLAUSIBLE_PAGES = 20
_SNIPPET_CHARS = 1500
# Pages read for scoring. The front matter carries the document type, and
# reading a 400-page prospectus in full to sort a queue is wasteful.
_PAGES_TO_READ = 6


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


def _heuristic_score(
    *, url: str, filename: str, extracted: ExtractedText
) -> Score:
    haystack = " ".join(
        [url.lower(), filename.lower(), extracted.title.lower(), extracted.text.lower()]
    )

    score = 0.15  # nothing is impossible until we've looked
    hits: list[str] = []
    for term, weight in _POSITIVE_TERMS.items():
        if term in haystack:
            score += weight
            hits.append(term)

    misses: list[str] = []
    for term, weight in _NEGATIVE_TERMS.items():
        if term in haystack:
            score -= weight
            misses.append(term)

    shape_notes: list[str] = []
    if extracted.page_count is not None:
        if extracted.page_count >= _MIN_PLAUSIBLE_PAGES:
            score += 0.12
            shape_notes.append(f"{extracted.page_count} pages")
        else:
            score -= 0.18
            shape_notes.append(f"only {extracted.page_count} pages")

    if extracted.error:
        score -= 0.05
        shape_notes.append("text could not be extracted")

    score = max(0.0, min(1.0, score))

    parts: list[str] = []
    if hits:
        parts.append("matched " + ", ".join(f"'{h}'" for h in hits[:6]))
    if misses:
        parts.append("counter-indicators " + ", ".join(f"'{m}'" for m in misses[:4]))
    if shape_notes:
        parts.append("; ".join(shape_notes))
    if not parts:
        parts.append("no prospectus vocabulary found in the opening pages")

    return Score(
        value=round(score, 3),
        reasoning="Heuristics: " + "; ".join(parts) + ".",
        scored_by="heuristics",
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
            scored_by="heuristics",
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
    heuristic = _heuristic_score(url=url, filename=filename, extracted=extracted)

    if adapter is not None and adapter.weights_path:
        model_score = _adapter_score(
            url=url,
            filename=filename,
            extracted=extracted,
            adapter=adapter,
            task=task,
        )
        if model_score is not None:
            # Keep the heuristic rationale visible next to the model's —
            # a reviewer auditing a bad queue needs both.
            model_score.reasoning = (
                f"{model_score.reasoning} ({heuristic.reasoning})"
            )
            return extracted, model_score

    return extracted, heuristic
