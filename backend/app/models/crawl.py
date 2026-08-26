"""Crawl domain: registered sources, crawl runs, and document candidates.

A CrawlSource is a governed seed — an issuer IR page, an exchange listing
index, a regulator's publication feed — plus the domains the spider may
follow links into. A CrawlRun is one execution against a source. A
Candidate is one discovered document awaiting an analyst's verdict.

Nothing a crawl finds enters a dataset on its own: candidates land in a
review queue, and only an approval promotes one. Every decision is also
kept as labelled training data, so the relevance classifier the spider
scores with can be re-trained on the reviewer's own judgements.
"""
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel
from pydantic import Field as PydanticField
from sqlalchemy import JSON, Column
from sqlmodel import Field, SQLModel

CrawlStatus = Literal["queued", "running", "completed", "failed", "stopped"]
# "skipped" = scored below the source's relevance floor, so it never
# reached the review queue. Kept rather than discarded: a false negative
# has to be findable, and rescuing one is a valuable training signal.
CandidateStatus = Literal["pending", "approved", "rejected", "skipped"]

# Deterministic id for the dataset that accumulates reviewer verdicts.
# Stable so every crawl's feedback lands in one place, ready to fine-tune.
FEEDBACK_DATASET_ID = "ds_spider_relevance"


class CrawlSource(BaseModel):
    """A governed starting point for the spider."""

    id: str
    name: str
    root_url: str = PydanticField(alias="rootUrl")
    # The spider follows links only into these hosts. Defaults to the
    # root URL's own host when left empty — never "anywhere the links go".
    allowed_domains: list[str] = PydanticField(
        default_factory=list, alias="allowedDomains"
    )
    max_depth: int = PydanticField(default=2, alias="maxDepth")
    max_pages: int = PydanticField(default=100, alias="maxPages")
    # Seconds to wait between requests to the same host. Politeness is a
    # requirement, not a tuning knob — the floor is enforced in the spider.
    delay_seconds: float = PydanticField(default=1.0, alias="delaySeconds")
    # Documents scoring below this are filed as "skipped" instead of
    # entering the review queue. 0 queues everything.
    relevance_floor: float = PydanticField(default=0.25, alias="relevanceFloor")
    enabled: bool = True
    notes: str = ""
    created_at: datetime = PydanticField(alias="createdAt")

    model_config = {"populate_by_name": True}


class CrawlSourceCreate(BaseModel):
    name: str
    root_url: str = PydanticField(alias="rootUrl")
    allowed_domains: list[str] = PydanticField(
        default_factory=list, alias="allowedDomains"
    )
    max_depth: int = PydanticField(default=2, alias="maxDepth")
    max_pages: int = PydanticField(default=100, alias="maxPages")
    delay_seconds: float = PydanticField(default=1.0, alias="delaySeconds")
    relevance_floor: float = PydanticField(default=0.25, alias="relevanceFloor")
    enabled: bool = True
    notes: str = ""

    model_config = {"populate_by_name": True}


class CrawlEvent(BaseModel):
    """One line in the live activity log the analyst follows along with.

    Kept deliberately small and append-only: the log is the spider's
    audit trail, and it's also what makes an unattended crawl legible
    while it runs.
    """

    at: datetime
    kind: str
    message: str
    url: str | None = None

    model_config = {"populate_by_name": True}


class CrawlRun(BaseModel):
    id: str
    source_id: str = PydanticField(alias="sourceId")
    source_name: str = PydanticField(alias="sourceName")
    status: CrawlStatus
    progress: float = 0.0
    pages_visited: int = PydanticField(default=0, alias="pagesVisited")
    pages_queued: int = PydanticField(default=0, alias="pagesQueued")
    candidates_found: int = PydanticField(default=0, alias="candidatesFound")
    bytes_downloaded: int = PydanticField(default=0, alias="bytesDownloaded")
    # Set by the API when the analyst hits Stop; the spider checks it
    # between requests and winds down cleanly rather than being killed.
    stop_requested: bool = PydanticField(default=False, alias="stopRequested")
    events: list[CrawlEvent] = PydanticField(default_factory=list)
    error: str | None = None
    started_at: datetime = PydanticField(alias="startedAt")
    finished_at: datetime | None = PydanticField(default=None, alias="finishedAt")

    model_config = {"populate_by_name": True}


class CrawlRunCreate(BaseModel):
    source_id: str = PydanticField(alias="sourceId")

    model_config = {"populate_by_name": True}


class Candidate(BaseModel):
    """A discovered document awaiting (or carrying) a reviewer's verdict."""

    id: str
    run_id: str = PydanticField(alias="runId")
    source_id: str = PydanticField(alias="sourceId")
    url: str
    filename: str
    # SHA-256 of the fetched bytes. Dedupes the same prospectus served
    # from several URLs, within and across runs.
    content_hash: str = PydanticField(alias="contentHash")
    byte_size: int = PydanticField(alias="byteSize")
    content_type: str = PydanticField(alias="contentType")
    http_status: int = PydanticField(alias="httpStatus")
    referrer: str | None = None
    title: str = ""
    text_snippet: str = PydanticField(default="", alias="textSnippet")
    page_count: int | None = PydanticField(default=None, alias="pageCount")
    score: float = 0.0
    reasoning: str = ""
    # Which model produced `score`, or "heuristics" when no relevance
    # adapter was bound. Recorded so a queue reviewed under an old
    # classifier stays interpretable.
    scored_by: str = PydanticField(default="heuristics", alias="scoredBy")
    # Instrument classes the scorer identified — MREL-eligible ones when
    # in scope, the disqualifying ones (covered bond, securitisation)
    # when not. Shown as chips so triage doesn't require reading prose.
    instrument_classes: list[str] = PydanticField(
        default_factory=list, alias="instrumentClasses"
    )
    status: CandidateStatus = "pending"
    reviewer: str | None = None
    decision_note: str = PydanticField(default="", alias="decisionNote")
    decided_at: datetime | None = PydanticField(default=None, alias="decidedAt")
    # Where the approved PDF was written. Null until approved.
    stored_path: str | None = PydanticField(default=None, alias="storedPath")
    fetched_at: datetime = PydanticField(alias="fetchedAt")

    model_config = {"populate_by_name": True}


class CandidateDecision(BaseModel):
    """Client payload to approve or reject one candidate."""

    decision: Literal["approved", "rejected"]
    reviewer: str = "analyst"
    note: str = ""

    model_config = {"populate_by_name": True}


class BulkCandidateDecision(BaseModel):
    """Decide several candidates at once from the queue's bulk controls."""

    candidate_ids: list[str] = PydanticField(alias="candidateIds")
    decision: Literal["approved", "rejected"]
    reviewer: str = "analyst"
    note: str = ""

    model_config = {"populate_by_name": True}


# ---- tables ---------------------------------------------------------------


class CrawlSourceTable(SQLModel, table=True):
    __tablename__ = "crawl_source"

    id: str = Field(primary_key=True)
    name: str
    root_url: str
    allowed_domains: list = Field(default_factory=list, sa_column=Column(JSON))
    max_depth: int = 2
    max_pages: int = 100
    delay_seconds: float = 1.0
    relevance_floor: float = 0.25
    enabled: bool = True
    notes: str = ""
    created_at: datetime

    def to_api(self) -> CrawlSource:
        return CrawlSource(
            id=self.id,
            name=self.name,
            rootUrl=self.root_url,
            allowedDomains=list(self.allowed_domains or []),
            maxDepth=self.max_depth,
            maxPages=self.max_pages,
            delaySeconds=self.delay_seconds,
            relevanceFloor=self.relevance_floor,
            enabled=self.enabled,
            notes=self.notes or "",
            createdAt=self.created_at,
        )

    @classmethod
    def from_api(cls, source: CrawlSource) -> "CrawlSourceTable":
        return cls(
            id=source.id,
            name=source.name,
            root_url=source.root_url,
            allowed_domains=list(source.allowed_domains),
            max_depth=source.max_depth,
            max_pages=source.max_pages,
            delay_seconds=source.delay_seconds,
            relevance_floor=source.relevance_floor,
            enabled=source.enabled,
            notes=source.notes,
            created_at=source.created_at,
        )


class CrawlRunTable(SQLModel, table=True):
    __tablename__ = "crawl_run"

    id: str = Field(primary_key=True)
    source_id: str
    source_name: str
    status: str
    progress: float = 0.0
    pages_visited: int = 0
    pages_queued: int = 0
    candidates_found: int = 0
    bytes_downloaded: int = 0
    stop_requested: bool = False
    events: list = Field(default_factory=list, sa_column=Column(JSON))
    error: str | None = None
    started_at: datetime
    finished_at: datetime | None = None

    def to_api(self) -> CrawlRun:
        return CrawlRun(
            id=self.id,
            sourceId=self.source_id,
            sourceName=self.source_name,
            status=self.status,  # type: ignore[arg-type]
            progress=self.progress,
            pagesVisited=self.pages_visited,
            pagesQueued=self.pages_queued,
            candidatesFound=self.candidates_found,
            bytesDownloaded=self.bytes_downloaded,
            stopRequested=bool(self.stop_requested),
            events=[CrawlEvent(**e) for e in (self.events or [])],
            error=self.error,
            startedAt=self.started_at,
            finishedAt=self.finished_at,
        )

    @classmethod
    def from_api(cls, run: CrawlRun) -> "CrawlRunTable":
        return cls(
            id=run.id,
            source_id=run.source_id,
            source_name=run.source_name,
            status=run.status,
            progress=run.progress,
            pages_visited=run.pages_visited,
            pages_queued=run.pages_queued,
            candidates_found=run.candidates_found,
            bytes_downloaded=run.bytes_downloaded,
            stop_requested=run.stop_requested,
            events=[e.model_dump(by_alias=False, mode="json") for e in run.events],
            error=run.error,
            started_at=run.started_at,
            finished_at=run.finished_at,
        )


class CandidateTable(SQLModel, table=True):
    __tablename__ = "crawl_candidate"

    id: str = Field(primary_key=True)
    run_id: str
    source_id: str
    url: str
    filename: str
    content_hash: str = Field(index=True)
    byte_size: int
    content_type: str
    http_status: int
    referrer: str | None = None
    title: str = ""
    text_snippet: str = ""
    page_count: int | None = None
    score: float = 0.0
    reasoning: str = ""
    scored_by: str = "heuristics"
    instrument_classes: list = Field(default_factory=list, sa_column=Column(JSON))
    status: str = "pending"
    reviewer: str | None = None
    decision_note: str = ""
    decided_at: datetime | None = None
    stored_path: str | None = None
    fetched_at: datetime
    # Raw bytes live on disk under data/crawl-cache; the row keeps only
    # the path so the DB stays small enough to stay quick.
    cache_path: str | None = None

    def to_api(self) -> Candidate:
        return Candidate(
            id=self.id,
            runId=self.run_id,
            sourceId=self.source_id,
            url=self.url,
            filename=self.filename,
            contentHash=self.content_hash,
            byteSize=self.byte_size,
            contentType=self.content_type,
            httpStatus=self.http_status,
            referrer=self.referrer,
            title=self.title or "",
            textSnippet=self.text_snippet or "",
            pageCount=self.page_count,
            score=self.score,
            reasoning=self.reasoning or "",
            scoredBy=self.scored_by or "heuristics",
            instrumentClasses=list(self.instrument_classes or []),
            status=self.status,  # type: ignore[arg-type]
            reviewer=self.reviewer,
            decisionNote=self.decision_note or "",
            decidedAt=self.decided_at,
            storedPath=self.stored_path,
            fetchedAt=self.fetched_at,
        )

    @classmethod
    def from_api(
        cls, candidate: Candidate, *, cache_path: str | None = None
    ) -> "CandidateTable":
        return cls(
            id=candidate.id,
            run_id=candidate.run_id,
            source_id=candidate.source_id,
            url=candidate.url,
            filename=candidate.filename,
            content_hash=candidate.content_hash,
            byte_size=candidate.byte_size,
            content_type=candidate.content_type,
            http_status=candidate.http_status,
            referrer=candidate.referrer,
            title=candidate.title,
            text_snippet=candidate.text_snippet,
            page_count=candidate.page_count,
            score=candidate.score,
            reasoning=candidate.reasoning,
            scored_by=candidate.scored_by,
            instrument_classes=list(candidate.instrument_classes),
            status=candidate.status,
            reviewer=candidate.reviewer,
            decision_note=candidate.decision_note,
            decided_at=candidate.decided_at,
            stored_path=candidate.stored_path,
            fetched_at=candidate.fetched_at,
            cache_path=cache_path,
        )


def candidate_feedback_row(candidate: Candidate) -> dict[str, Any]:
    """Turn a decided candidate into a labelled training row.

    The excerpt deliberately carries the same evidence the reviewer saw —
    URL, title, and opening text — so a classifier trained on these rows
    learns from the analyst's judgement rather than from features the
    analyst never looked at.
    """
    return {
        "label": "relevant" if candidate.status == "approved" else "not_relevant",
        "excerpt": (
            f"URL: {candidate.url}\n"
            f"Filename: {candidate.filename}\n"
            f"Title: {candidate.title or '(none)'}\n"
            f"Pages: {candidate.page_count if candidate.page_count else 'unknown'}\n"
            f"Size: {candidate.byte_size:,} bytes\n\n"
            f"{candidate.text_snippet}"
        ),
        "rationale": candidate.decision_note
        or f"Marked {candidate.status} by {candidate.reviewer or 'analyst'}.",
        "candidateId": candidate.id,
        "sourceUrl": candidate.url,
    }
