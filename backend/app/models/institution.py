"""The bank universe, and the loop that finds each bank's debt-IR page.

This is the document-review loop one level up. There, the spider finds
candidate *documents* and an analyst decides which belong in the corpus.
Here, a discovery agent visits a bank's own website and proposes
candidate *pages* — a debt-investor or funding page — and an analyst
decides which become registered CrawlSources.

The same feedback principle applies: every verdict is kept as labelled
training data, so the classifier that ranks the next batch of candidate
pages is trained on the reviewer's own judgement.

An Institution with no `domain` is *unresolved*: we know the bank exists
but not where its website is. Those are tracked rather than dropped,
because at EU-wide scale the gap between "banks that exist" and "banks
we can crawl" is the number that actually governs coverage.
"""
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel
from pydantic import Field as PydanticField
from sqlalchemy import JSON, Column
from sqlmodel import Field, SQLModel

DiscoveryStatus = Literal["queued", "running", "completed", "failed", "stopped"]
SourceCandidateStatus = Literal["pending", "approved", "rejected", "skipped"]

# Feedback dataset + task for the "is this a debt-IR page?" classifier.
IR_FEEDBACK_DATASET_ID = "ds_ir_page_relevance"
IR_RELEVANCE_TASK_ID = "ir_page_relevance"


class Institution(BaseModel):
    """One credit institution in the universe under consideration."""

    id: str
    name: str
    country: str = ""
    lei: str | None = None
    # Website host, once known. None means unresolved — the bank is in
    # the universe but we have no site to crawl.
    domain: str | None = None
    # An explicit page to start discovery from, when the analyst already
    # knows it (as in a hand-curated seed list).
    seed_url: str | None = PydanticField(default=None, alias="seedUrl")
    # Set once a candidate page has been approved into the source registry.
    source_id: str | None = PydanticField(default=None, alias="sourceId")
    notes: str = ""
    created_at: datetime = PydanticField(alias="createdAt")

    model_config = {"populate_by_name": True}


class InstitutionImport(BaseModel):
    """Bulk import payload.

    `text` accepts either one URL per line (the hand-curated seed-list
    shape) or `name,country,domain` rows. Mixed input is fine — each
    line is classified on its own.
    """

    text: str
    default_country: str = PydanticField(default="", alias="defaultCountry")

    model_config = {"populate_by_name": True}


class DiscoveryRun(BaseModel):
    """One batch pass over a set of institutions."""

    id: str
    status: DiscoveryStatus
    progress: float = 0.0
    institutions_total: int = PydanticField(default=0, alias="institutionsTotal")
    institutions_done: int = PydanticField(default=0, alias="institutionsDone")
    pages_visited: int = PydanticField(default=0, alias="pagesVisited")
    candidates_found: int = PydanticField(default=0, alias="candidatesFound")
    stop_requested: bool = PydanticField(default=False, alias="stopRequested")
    events: list[dict[str, Any]] = PydanticField(default_factory=list)
    error: str | None = None
    started_at: datetime = PydanticField(alias="startedAt")
    finished_at: datetime | None = PydanticField(default=None, alias="finishedAt")

    model_config = {"populate_by_name": True}


class DiscoveryRunCreate(BaseModel):
    """Which institutions to sweep. Empty = every resolved institution
    that hasn't got an approved source yet."""

    institution_ids: list[str] = PydanticField(
        default_factory=list, alias="institutionIds"
    )
    max_pages_per_site: int = PydanticField(
        default=40, alias="maxPagesPerSite"
    )
    max_depth: int = PydanticField(default=2, alias="maxDepth")
    relevance_floor: float = PydanticField(default=0.35, alias="relevanceFloor")

    model_config = {"populate_by_name": True}


class SourceCandidate(BaseModel):
    """A page proposed as a bank's debt-investor source."""

    id: str
    discovery_run_id: str = PydanticField(alias="discoveryRunId")
    institution_id: str = PydanticField(alias="institutionId")
    institution_name: str = PydanticField(alias="institutionName")
    url: str
    title: str = ""
    score: float = 0.0
    reasoning: str = ""
    scored_by: str = PydanticField(default="ir-heuristics", alias="scoredBy")
    # Named signals behind the score — shown as chips so a reviewer can
    # see why a page was proposed without reading the whole rationale.
    signals: list[str] = PydanticField(default_factory=list)
    # How many PDFs the page links to. The single best indicator that a
    # page is a document index rather than marketing copy.
    pdf_link_count: int = PydanticField(default=0, alias="pdfLinkCount")
    text_snippet: str = PydanticField(default="", alias="textSnippet")
    status: SourceCandidateStatus = "pending"
    reviewer: str | None = None
    decision_note: str = PydanticField(default="", alias="decisionNote")
    decided_at: datetime | None = PydanticField(default=None, alias="decidedAt")
    created_source_id: str | None = PydanticField(
        default=None, alias="createdSourceId"
    )
    # Set when a reviewer replaced this page with a better one, and on the
    # replacement pointing back. Keeps the correction legible in the queue
    # instead of looking like an unexplained reject next to a stray approve.
    superseded_by_url: str | None = PydanticField(
        default=None, alias="supersededByUrl"
    )
    supplied_by_reviewer: bool = PydanticField(
        default=False, alias="suppliedByReviewer"
    )
    found_at: datetime = PydanticField(alias="foundAt")

    model_config = {"populate_by_name": True}


class SourceCandidateDecision(BaseModel):
    decision: Literal["approved", "rejected"]
    reviewer: str = "analyst"
    note: str = ""
    # Crawl settings to give the CrawlSource an approval creates.
    max_depth: int = PydanticField(default=3, alias="maxDepth")
    max_pages: int = PydanticField(default=400, alias="maxPages")
    # A better page the reviewer knows about. When set, the proposed page
    # is rejected and this one is fetched, scored, and registered in its
    # place. Worth far more than a plain rejection: it yields a hard
    # negative and the matching true positive from the same bank.
    alternative_url: str | None = PydanticField(
        default=None, alias="alternativeUrl"
    )

    model_config = {"populate_by_name": True}


# ---- tables ---------------------------------------------------------------


class InstitutionTable(SQLModel, table=True):
    __tablename__ = "institution"

    id: str = Field(primary_key=True)
    name: str
    country: str = ""
    lei: str | None = None
    domain: str | None = Field(default=None, index=True)
    seed_url: str | None = None
    source_id: str | None = None
    notes: str = ""
    created_at: datetime

    def to_api(self) -> Institution:
        return Institution(
            id=self.id,
            name=self.name,
            country=self.country or "",
            lei=self.lei,
            domain=self.domain,
            seedUrl=self.seed_url,
            sourceId=self.source_id,
            notes=self.notes or "",
            createdAt=self.created_at,
        )


class DiscoveryRunTable(SQLModel, table=True):
    __tablename__ = "discovery_run"

    id: str = Field(primary_key=True)
    status: str
    progress: float = 0.0
    institutions_total: int = 0
    institutions_done: int = 0
    pages_visited: int = 0
    candidates_found: int = 0
    stop_requested: bool = False
    events: list = Field(default_factory=list, sa_column=Column(JSON))
    error: str | None = None
    started_at: datetime
    finished_at: datetime | None = None

    def to_api(self) -> DiscoveryRun:
        return DiscoveryRun(
            id=self.id,
            status=self.status,  # type: ignore[arg-type]
            progress=self.progress,
            institutionsTotal=self.institutions_total,
            institutionsDone=self.institutions_done,
            pagesVisited=self.pages_visited,
            candidatesFound=self.candidates_found,
            stopRequested=bool(self.stop_requested),
            events=list(self.events or []),
            error=self.error,
            startedAt=self.started_at,
            finishedAt=self.finished_at,
        )


class SourceCandidateTable(SQLModel, table=True):
    __tablename__ = "source_candidate"

    id: str = Field(primary_key=True)
    discovery_run_id: str = Field(index=True)
    institution_id: str = Field(index=True)
    institution_name: str
    url: str
    title: str = ""
    score: float = 0.0
    reasoning: str = ""
    scored_by: str = "ir-heuristics"
    signals: list = Field(default_factory=list, sa_column=Column(JSON))
    pdf_link_count: int = 0
    text_snippet: str = ""
    status: str = "pending"
    reviewer: str | None = None
    decision_note: str = ""
    decided_at: datetime | None = None
    created_source_id: str | None = None
    superseded_by_url: str | None = None
    supplied_by_reviewer: bool = False
    found_at: datetime

    def to_api(self) -> SourceCandidate:
        return SourceCandidate(
            id=self.id,
            discoveryRunId=self.discovery_run_id,
            institutionId=self.institution_id,
            institutionName=self.institution_name,
            url=self.url,
            title=self.title or "",
            score=self.score,
            reasoning=self.reasoning or "",
            scoredBy=self.scored_by or "ir-heuristics",
            signals=list(self.signals or []),
            pdfLinkCount=self.pdf_link_count,
            textSnippet=self.text_snippet or "",
            status=self.status,  # type: ignore[arg-type]
            reviewer=self.reviewer,
            decisionNote=self.decision_note or "",
            decidedAt=self.decided_at,
            createdSourceId=self.created_source_id,
            supersededByUrl=self.superseded_by_url,
            suppliedByReviewer=bool(self.supplied_by_reviewer),
            foundAt=self.found_at,
        )


def ir_feedback_row(candidate: SourceCandidate) -> dict[str, Any]:
    """A reviewer verdict on a candidate page, as a labelled training row.

    Carries the evidence the reviewer actually saw — URL, title, PDF-link
    count, opening text — so the classifier learns from their judgement
    rather than from features they never looked at.
    """
    if candidate.superseded_by_url:
        rationale = (
            f"Reviewer replaced this with a better page: "
            f"{candidate.superseded_by_url}."
        )
    elif candidate.supplied_by_reviewer:
        rationale = "Supplied by the reviewer as the correct page."
    else:
        rationale = ""

    return {
        "label": "ir_page" if candidate.status == "approved" else "not_ir_page",
        "excerpt": (
            f"Institution: {candidate.institution_name}\n"
            f"URL: {candidate.url}\n"
            f"Title: {candidate.title or '(none)'}\n"
            f"PDF links on page: {candidate.pdf_link_count}\n"
            f"Signals: {', '.join(candidate.signals) or 'none'}\n\n"
            f"{candidate.text_snippet}"
        ),
        "rationale": candidate.decision_note
        or rationale
        or f"Marked {candidate.status} by {candidate.reviewer or 'analyst'}.",
        "candidateId": candidate.id,
        "sourceUrl": candidate.url,
    }
