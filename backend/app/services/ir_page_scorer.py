"""Decide whether an HTML page is a bank's debt-investor source page.

The target is the page an analyst would bookmark as "where this bank
publishes its prospectuses" — a debt-investor, funding, or fixed-income
index. Not the corporate homepage, not equity IR, not press releases.

Signals, in rough order of usefulness:

  1. **PDF links on the page.** A debt-IR index links its base
     prospectus, supplements, and final terms. A marketing page links
     none. This is the strongest single discriminator and the one a
     keyword list can't fake.
  2. **URL path.** /debt-investors, /fixed-income, /funding-and-capital
     are written by people who mean it.
  3. **Vocabulary.** "base prospectus", "EMTN programme", "final terms",
     "MREL", "senior non-preferred".
  4. **Counter-signals.** Careers, press, privacy, retail products, and
     equity-only IR pages.

As with document scoring, this is the fallback until an adapter has been
trained on the reviewer's decisions — and it only ranks the queue. A page
becomes a registered source when a human approves it.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import urlparse

from app.models.adapter import Adapter
from app.models.task import Task
from app.services.spider import FetchedPage

_SNIPPET_CHARS = 1200

# Path fragments, scored on the URL alone. Multilingual on purpose: an
# EU-wide sweep meets German, French, Italian, Spanish, Dutch, Nordic,
# Polish and Greek sites, and English-only signals would systematically
# miss most of the continent.
_PATH_SIGNALS: dict[str, tuple[str, float]] = {
    "debt investors": (
        r"debt[-_/]?investor|investor[-_/]?debt|glaeubiger|gl[aä]ubiger|"
        r"investisseurs?[-_/]?dette|obbligazionisti|inversores[-_/]?deuda|"
        r"obligatiehouders",
        0.34,
    ),
    "fixed income": (
        r"fixed[-_/]?income|renten|reddito[-_/]?fisso|renta[-_/]?fija|"
        r"taux[-_/]?fixe",
        0.32,
    ),
    "funding & capital": (
        r"funding|refinanzierung|financement|finanziamento|financiacion|"
        r"capital[-_/]?instruments|capital[-_/]?securities|kapitalmarkt|"
        r"funding[-_/]?rating",
        0.24,
    ),
    "bonds / notes": (
        r"bondholder|creditor|noteholder|anleihen|schuldverschreibung|"
        r"obligations?|obbligazioni|obligaciones|obligaties|obligationer|"
        r"obligacje|bonds?|emissionen|emisiones|emissies",
        0.26,
    ),
    "debt programme": (
        r"emtn|mtn[-_/]?programme|issuance[-_/]?programme|"
        r"emissionsprogramm|programme[-_/]?emission",
        0.30,
    ),
    "investor relations": (
        r"investor|investoren|investisseurs|"
        r"investitori|inversores|beleggers|investorer|inwestorzy|"
        r"relacje[-_/]?inwestorskie|aktionaere|accionistas",
        0.14,
    ),
    "prospectus path": (
        r"prospectus|prospectuses|basisprospekt|prospekt|prospetto|folleto|"
        r"basisprospectus|prospeto",
        0.28,
    ),
}

# Vocabulary in the visible text.
_TEXT_SIGNALS: dict[str, tuple[str, float]] = {
    "base prospectus": (r"base prospectus", 0.26),
    "final terms": (r"final terms", 0.20),
    "EMTN programme": (r"\bemtn\b|medium[- ]term note", 0.22),
    "MREL": (r"\bmrel\b|minimum requirement for own funds|eligible liabilities", 0.22),
    "capital instruments": (
        r"senior non[- ]?preferred|\btier 2\b|additional tier 1|\bat1\b|"
        r"subordinated notes|covered bond",
        0.18,
    ),
    "issuance data": (r"outstanding (notes|issues|bonds)|isin|credit rating", 0.12),
}

# Pages that look investor-ish but are not a document index.
_NEGATIVE_SIGNALS: dict[str, tuple[str, float]] = {
    "careers": (
        r"/careers?|/jobs?|vacanc|karriere|stellenangebote|carriere|"
        r"empleo|werken-bij|kariera",
        0.40,
    ),
    "press / news": (
        r"/news|/press|/media|press[- ]release|presse|prensa|stampa|nieuws|"
        r"aktuelles|comunicati",
        0.26,
    ),
    "legal / privacy": (
        r"/privacy|/cookie|/disclaimer|/terms|datenschutz|privacidad|"
        r"privacy-?verklaring|mentions-legales|impressum|seguranca|seguran",
        0.36,
    ),
    "retail products": (
        r"/mortgage|/savings|/current[- ]account|/loans?|/insurance|/pension|"
        r"hypothek|sparen|kredit|prestito|hipoteca|prestamo|particulares|"
        r"particulieren|privatkunden|conta[s]?-?", 
        0.30,
    ),
    "equity only": (r"share[- ]price|annual general meeting|dividend policy", 0.14),
    "search / listing chrome": (r"/search|/sitemap|/rss", 0.34),
}

# PDF-link thresholds. A handful of documents is the signature of an
# index page; one stray PDF is not.
_PDF_BANDS: list[tuple[int, float, str]] = [
    (12, 0.34, "links 12+ PDFs"),
    (5, 0.26, "links 5+ PDFs"),
    (2, 0.14, "links 2+ PDFs"),
    (1, 0.04, "links 1 PDF"),
]


@dataclass
class PageScore:
    value: float
    reasoning: str
    scored_by: str
    signals: list[str] = field(default_factory=list)


def _normalise(text: str) -> str:
    return re.sub(r"[\s\-_]+", " ", (text or "").lower()).strip()


def assess_page(page: FetchedPage) -> PageScore:
    """Score one page. Returns the value plus the named signals behind it."""
    path = (urlparse(page.url).path or "/").lower()
    raw_url = page.url.lower()
    text = _normalise(page.text)
    title = _normalise(page.title)
    haystack = f"{title} {text}"

    score = 0.0
    hits: list[str] = []

    for label, (pattern, weight) in _PATH_SIGNALS.items():
        if re.search(pattern, raw_url):
            score += weight
            hits.append(label)

    for label, (pattern, weight) in _TEXT_SIGNALS.items():
        if re.search(pattern, haystack):
            score += weight
            hits.append(label)

    pdf_count = len(page.pdf_links())
    for threshold, weight, label in _PDF_BANDS:
        if pdf_count >= threshold:
            score += weight
            hits.append(label)
            break

    misses: list[str] = []
    for label, (pattern, weight) in _NEGATIVE_SIGNALS.items():
        if re.search(pattern, raw_url) or re.search(pattern, title):
            score -= weight
            misses.append(label)

    # A page with the right words but nothing to download is usually an
    # explainer, not the index we want to register as a source.
    if pdf_count == 0 and score > 0.4:
        score -= 0.18
        misses.append("no documents linked")

    score = max(0.0, min(1.0, score))

    parts: list[str] = []
    if hits:
        parts.append("matched " + ", ".join(hits[:6]))
    if misses:
        parts.append("against: " + ", ".join(misses[:4]))
    if not parts:
        parts.append("no debt-investor signals found")

    return PageScore(
        value=round(score, 3),
        reasoning="; ".join(parts) + ".",
        scored_by="ir-heuristics",
        signals=hits[:8],
    )


def _adapter_score(
    page: FetchedPage, adapter: Adapter, task: Task | None
) -> PageScore | None:
    """Ask a trained IR-page classifier. None when it can't answer."""
    template = (task.prompt_template if task else "") or (
        "Is the following web page a bank's debt-investor page, where debt "
        "prospectuses and final terms are published? Answer 'ir_page' or "
        "'not_ir_page'.\n\n{document}"
    )
    document = (
        f"URL: {page.url}\nTitle: {page.title or '(none)'}\n"
        f"PDF links on page: {len(page.pdf_links())}\n\n{page.text[:_SNIPPET_CHARS]}"
    )
    try:
        prompt = template.replace("{document}", document)
    except Exception:
        prompt = document

    try:
        from app.services import hf_inference

        result = hf_inference.generate(
            prompt=prompt,
            base_model=adapter.base_model,
            weights_path=adapter.weights_path or "",
        )
    except Exception:
        return None

    if getattr(result, "error", None) or not getattr(result, "response", ""):
        return None

    answer = str(result.response).strip().lower()
    if "not_ir_page" in answer or "not ir" in answer:
        value = 0.15
    elif "ir_page" in answer:
        value = 0.85
    else:
        return None

    return PageScore(
        value=value,
        reasoning=(
            f"IR-page classifier {adapter.id} v{adapter.version} answered "
            f"'{answer[:60]}'."
        ),
        scored_by=f"{adapter.id} v{adapter.version}",
    )


def score_page(
    page: FetchedPage,
    *,
    adapter: Adapter | None = None,
    task: Task | None = None,
) -> PageScore:
    heuristic = assess_page(page)
    if adapter is not None and adapter.weights_path:
        model = _adapter_score(page, adapter, task)
        if model is not None:
            model.reasoning = f"{model.reasoning} ({heuristic.reasoning})"
            model.signals = heuristic.signals
            return model
    return heuristic
