"""Spider routes: sources, crawl runs, and the candidate review queue.

POST /crawl/runs starts a crawl on a background thread and returns the
queued row immediately; the frontend polls /crawl/runs/{id} to follow
along. Candidates land in a review queue — approving one copies the PDF
into the crawled-documents library and records the verdict as labelled
training data, so the next crawl can be scored by a classifier trained
on the reviewer's own judgement.
"""
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel
from pydantic import Field as PydanticField
from sqlalchemy import func
from sqlmodel import Session, select

from app.db import engine, get_session
from app.models.crawl import (
    FEEDBACK_DATASET_ID,
    BulkCandidateDecision,
    Candidate,
    CandidateDecision,
    CandidateTable,
    CrawlRun,
    CrawlRunCreate,
    CrawlRunTable,
    CrawlSource,
    CrawlSourceCreate,
    CrawlSourceTable,
    candidate_feedback_row,
)
from app.models.dataset import Dataset, DatasetTable
from app.services.crawl_executor import (
    RELEVANCE_TASK_ID,
    execute_crawl,
    promote_candidate,
)
from app.services.spider import default_allowed_domains, normalise_domain

router = APIRouter(prefix="/crawl", tags=["crawl"])


# ---- sources --------------------------------------------------------------


@router.get(
    "/sources", response_model=list[CrawlSource], response_model_by_alias=True
)
def list_sources(session: Session = Depends(get_session)) -> list[CrawlSource]:
    rows = session.exec(select(CrawlSourceTable)).all()
    return [row.to_api() for row in rows]


@router.post(
    "/sources",
    response_model=CrawlSource,
    response_model_by_alias=True,
    status_code=status.HTTP_201_CREATED,
)
def create_source(
    payload: CrawlSourceCreate, session: Session = Depends(get_session)
) -> CrawlSource:
    root = payload.root_url.strip()
    if not root.lower().startswith(("http://", "https://")):
        raise HTTPException(
            status_code=422,
            detail="Root URL must start with http:// or https://",
        )

    # An empty allowlist means "this host only" — never "anywhere".
    domains = [normalise_domain(d) for d in payload.allowed_domains]
    domains = [d for d in domains if d] or default_allowed_domains(root)
    if not domains:
        raise HTTPException(
            status_code=422, detail="Could not derive a host from the root URL."
        )

    source = CrawlSource(
        id=f"src_{uuid.uuid4().hex[:10]}",
        name=payload.name.strip() or root,
        rootUrl=root,
        allowedDomains=domains,
        maxDepth=max(0, min(6, payload.max_depth)),
        maxPages=max(1, min(2000, payload.max_pages)),
        delaySeconds=max(0.5, min(30.0, payload.delay_seconds)),
        relevanceFloor=max(0.0, min(0.95, payload.relevance_floor)),
        enabled=payload.enabled,
        notes=payload.notes.strip(),
        createdAt=datetime.now(timezone.utc),
    )
    session.add(CrawlSourceTable.from_api(source))
    session.commit()
    return source


@router.put(
    "/sources/{source_id}",
    response_model=CrawlSource,
    response_model_by_alias=True,
)
def update_source(
    source_id: str,
    payload: CrawlSourceCreate,
    session: Session = Depends(get_session),
) -> CrawlSource:
    """Retune a source in place.

    Keeping the id matters: depth, page budget, and relevance floor are
    the dials an analyst turns between crawls, and delete-and-recreate
    would orphan the source's crawl history every time.
    """
    row = session.get(CrawlSourceTable, source_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Source not found")

    root = payload.root_url.strip()
    if not root.lower().startswith(("http://", "https://")):
        raise HTTPException(
            status_code=422,
            detail="Root URL must start with http:// or https://",
        )
    domains = [normalise_domain(d) for d in payload.allowed_domains]
    domains = [d for d in domains if d] or default_allowed_domains(root)
    if not domains:
        raise HTTPException(
            status_code=422, detail="Could not derive a host from the root URL."
        )

    row.name = payload.name.strip() or root
    row.root_url = root
    row.allowed_domains = domains
    row.max_depth = max(0, min(6, payload.max_depth))
    row.max_pages = max(1, min(2000, payload.max_pages))
    row.delay_seconds = max(0.5, min(30.0, payload.delay_seconds))
    row.relevance_floor = max(0.0, min(0.95, payload.relevance_floor))
    row.enabled = payload.enabled
    row.notes = payload.notes.strip()
    session.add(row)
    session.commit()
    session.refresh(row)
    return row.to_api()


@router.delete("/sources/{source_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_source(source_id: str, session: Session = Depends(get_session)) -> None:
    row = session.get(CrawlSourceTable, source_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Source not found")

    # Institutions point at the source approved for them. Leaving that
    # pointer behind would both dangle and make the institution look
    # already-sourced, so discovery would never sweep it again.
    from app.models.institution import InstitutionTable

    for institution in session.exec(
        select(InstitutionTable).where(InstitutionTable.source_id == source_id)
    ).all():
        institution.source_id = None
        session.add(institution)

    session.delete(row)
    session.commit()


# ---- runs -----------------------------------------------------------------


@router.get("/runs", response_model=list[CrawlRun], response_model_by_alias=True)
def list_runs(session: Session = Depends(get_session)) -> list[CrawlRun]:
    rows = session.exec(select(CrawlRunTable)).all()
    return [row.to_api() for row in rows]


@router.get("/runs/{run_id}", response_model=CrawlRun, response_model_by_alias=True)
def get_run(run_id: str, session: Session = Depends(get_session)) -> CrawlRun:
    row = session.get(CrawlRunTable, run_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Crawl run not found")
    return row.to_api()


@router.post(
    "/runs",
    response_model=CrawlRun,
    response_model_by_alias=True,
    status_code=status.HTTP_201_CREATED,
)
def start_run(
    payload: CrawlRunCreate, session: Session = Depends(get_session)
) -> CrawlRun:
    source_row = session.get(CrawlSourceTable, payload.source_id)
    if source_row is None:
        raise HTTPException(status_code=404, detail="Source not found")
    if not source_row.enabled:
        raise HTTPException(
            status_code=409,
            detail=f"Source {source_row.name!r} is disabled. Enable it to crawl.",
        )

    active = session.exec(
        select(CrawlRunTable).where(
            CrawlRunTable.source_id == payload.source_id,
            CrawlRunTable.status.in_(("queued", "running")),  # type: ignore[attr-defined]
        )
    ).first()
    if active is not None:
        raise HTTPException(
            status_code=409,
            detail=(
                f"A crawl of this source is already {active.status} "
                f"({active.id}). Stop it before starting another."
            ),
        )

    run = CrawlRun(
        id=f"crawl_{uuid.uuid4().hex[:12]}",
        sourceId=source_row.id,
        sourceName=source_row.name,
        status="queued",
        startedAt=datetime.now(timezone.utc),
    )
    session.add(CrawlRunTable.from_api(run))
    session.commit()

    thread = threading.Thread(
        target=execute_crawl, args=(run.id,), daemon=True, name=f"crawl-{run.id}"
    )
    thread.start()
    return run


@router.post(
    "/runs/{run_id}/stop", response_model=CrawlRun, response_model_by_alias=True
)
def stop_run(run_id: str, session: Session = Depends(get_session)) -> CrawlRun:
    """Ask a running crawl to wind down.

    Cooperative rather than a kill: the spider checks between requests,
    so an in-flight fetch finishes and everything already found stays
    queued for review.
    """
    row = session.get(CrawlRunTable, run_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Crawl run not found")
    if row.status not in ("queued", "running"):
        raise HTTPException(
            status_code=409, detail=f"Run is {row.status}, not running."
        )
    row.stop_requested = True
    session.add(row)
    session.commit()
    session.refresh(row)
    return row.to_api()


@router.delete("/runs/{run_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_run(run_id: str, session: Session = Depends(get_session)) -> None:
    row = session.get(CrawlRunTable, run_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Crawl run not found")
    if row.status in ("queued", "running"):
        raise HTTPException(
            status_code=409,
            detail="Stop the crawl before deleting it.",
        )
    for candidate in session.exec(
        select(CandidateTable).where(CandidateTable.run_id == run_id)
    ).all():
        session.delete(candidate)
    session.delete(row)
    session.commit()


# ---- candidates -----------------------------------------------------------


@router.get(
    "/candidates", response_model=list[Candidate], response_model_by_alias=True
)
def list_candidates(
    runId: str | None = None,
    status: str | None = None,
    session: Session = Depends(get_session),
) -> list[Candidate]:
    query = select(CandidateTable)
    if runId:
        query = query.where(CandidateTable.run_id == runId)
    if status:
        query = query.where(CandidateTable.status == status)
    rows = session.exec(query).all()
    # Highest-scoring first: the queue should open on the documents most
    # likely to be worth the reviewer's attention.
    return sorted(
        (row.to_api() for row in rows), key=lambda c: c.score, reverse=True
    )


class DocumentFilter(BaseModel):
    """Filter over the whole document library, across every crawl."""

    status: str | None = None
    source_id: str | None = PydanticField(default=None, alias="sourceId")
    instrument: str | None = None
    min_score: float | None = PydanticField(default=None, alias="minScore")
    max_score: float | None = PydanticField(default=None, alias="maxScore")
    q: str | None = None

    model_config = {"populate_by_name": True}


class BulkDocumentDecision(BaseModel):
    """Decide many documents at once — by explicit ids, or by filter.

    The filter form is what makes reviewing at volume tractable: "reject
    everything under 40% from this bank" is one call, not four hundred.
    `expectedCount` is a safety interlock — the client sends the count it
    showed the reviewer, and the server refuses if reality has moved.
    """

    decision: Literal["approved", "rejected"]
    reviewer: str = "analyst"
    note: str = ""
    ids: list[str] = PydanticField(default_factory=list)
    filter: DocumentFilter | None = None
    expected_count: int | None = PydanticField(
        default=None, alias="expectedCount"
    )

    model_config = {"populate_by_name": True}


def _apply_filter(query, f: DocumentFilter | None):
    if f is None:
        return query
    if f.status:
        query = query.where(CandidateTable.status == f.status)
    if f.source_id:
        query = query.where(CandidateTable.source_id == f.source_id)
    if f.min_score is not None:
        query = query.where(CandidateTable.score >= f.min_score)
    if f.max_score is not None:
        query = query.where(CandidateTable.score <= f.max_score)
    if f.q:
        like = f"%{f.q.lower()}%"
        query = query.where(
            func.lower(CandidateTable.filename).like(like)
            | func.lower(CandidateTable.url).like(like)
        )
    return query


@router.get("/documents")
def list_documents(
    status: str | None = None,
    sourceId: str | None = None,
    instrument: str | None = None,
    minScore: float | None = None,
    maxScore: float | None = None,
    q: str | None = None,
    limit: int = 100,
    offset: int = 0,
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    """The document library: every candidate from every crawl.

    Paginated and stripped of the text snippet, because a thousand rows
    each carrying 1.5KB of extracted prose is a slow page for no benefit
    — the snippet is fetched per document when a reviewer opens one.
    """
    f = DocumentFilter(
        status=status,
        sourceId=sourceId,
        instrument=instrument,
        minScore=minScore,
        maxScore=maxScore,
        q=q,
    )
    rows = session.exec(_apply_filter(select(CandidateTable), f)).all()

    # Instrument classes live in a JSON column, so filter in Python.
    if instrument:
        rows = [r for r in rows if instrument in (r.instrument_classes or [])]

    source_names = {
        s.id: s.name for s in session.exec(select(CrawlSourceTable)).all()
    }
    all_status_rows = session.exec(select(CandidateTable)).all()
    counts: dict[str, int] = {}
    for r in all_status_rows:
        counts[r.status] = counts.get(r.status, 0) + 1

    instruments: dict[str, int] = {}
    for r in all_status_rows:
        for cls in r.instrument_classes or []:
            instruments[cls] = instruments.get(cls, 0) + 1

    rows.sort(key=lambda r: (-r.score, r.filename))
    page = rows[offset : offset + max(1, min(500, limit))]

    return {
        "total": len(rows),
        "counts": counts,
        "instruments": instruments,
        "sources": [
            {"id": sid, "name": name} for sid, name in sorted(
                source_names.items(), key=lambda kv: kv[1].lower()
            )
        ],
        "items": [
            {
                "id": r.id,
                "filename": r.filename,
                "url": r.url,
                "sourceId": r.source_id,
                "sourceName": source_names.get(r.source_id, "—"),
                "score": r.score,
                "pageCount": r.page_count,
                "byteSize": r.byte_size,
                "instrumentClasses": list(r.instrument_classes or []),
                "reasoning": (r.reasoning or "")[:180],
                "status": r.status,
                "reviewer": r.reviewer,
                "storedPath": r.stored_path,
            }
            for r in page
        ],
    }


@router.get(
    "/candidates/{candidate_id}",
    response_model=Candidate,
    response_model_by_alias=True,
)
def get_candidate(
    candidate_id: str, session: Session = Depends(get_session)
) -> Candidate:
    row = session.get(CandidateTable, candidate_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Candidate not found")
    return row.to_api()


@router.post("/documents/decide")
def decide_documents(
    payload: BulkDocumentDecision, session: Session = Depends(get_session)
) -> dict[str, Any]:
    """Apply one verdict to many documents.

    Approved documents are promoted into the library and every decision
    is written to the feedback dataset, exactly as for a single verdict —
    reviewing in bulk must not produce weaker training data than
    reviewing one at a time.
    """
    if payload.ids:
        rows = [
            r
            for r in (session.get(CandidateTable, i) for i in payload.ids)
            if r is not None
        ]
    elif payload.filter is not None:
        rows = list(
            session.exec(_apply_filter(select(CandidateTable), payload.filter)).all()
        )
        if payload.filter.instrument:
            rows = [
                r
                for r in rows
                if payload.filter.instrument in (r.instrument_classes or [])
            ]
    else:
        raise HTTPException(
            status_code=422, detail="Supply either ids or a filter."
        )

    if not rows:
        raise HTTPException(status_code=404, detail="Nothing matched.")

    if payload.expected_count is not None and payload.expected_count != len(rows):
        raise HTTPException(
            status_code=409,
            detail=(
                f"Refusing: the filter now matches {len(rows)} document(s), "
                f"not the {payload.expected_count} you were shown. Refresh "
                "and try again."
            ),
        )

    reviewer = payload.reviewer.strip() or "analyst"
    for row in rows:
        _record_decision(
            session,
            row,
            decision=payload.decision,
            reviewer=reviewer,
            note=payload.note.strip(),
        )
    session.commit()
    return {"decided": len(rows), "decision": payload.decision}


@router.post("/candidates/rescore")
def rescore_candidates(
    runId: str | None = None, session: Session = Depends(get_session)
) -> dict[str, int | str]:
    """Re-score undecided candidates from their cached bytes.

    Used when the scope taxonomy changes or a relevance adapter is
    trained: the queue re-sorts without re-crawling, which matters when
    a crawl cost hundreds of megabytes to gather.

    Approved and rejected candidates are never touched — those are human
    decisions, and silently re-deciding them would corrupt both the
    library and the training data derived from them.
    """
    from app.services import candidate_scorer
    from app.services.crawl_executor import _relevance_adapter

    adapter, task = _relevance_adapter()

    query = select(CandidateTable).where(
        CandidateTable.status.in_(("pending", "skipped"))  # type: ignore[attr-defined]
    )
    if runId:
        query = query.where(CandidateTable.run_id == runId)
    rows = session.exec(query).all()

    floors: dict[str, float] = {}
    rescored = queued = skipped = missing = 0
    for row in rows:
        path = Path(row.cache_path) if row.cache_path else None
        if path is None or not path.exists():
            missing += 1
            continue
        if row.source_id not in floors:
            source_row = session.get(CrawlSourceTable, row.source_id)
            floors[row.source_id] = (
                source_row.relevance_floor if source_row is not None else 0.25
            )

        extracted, score = candidate_scorer.score_candidate(
            url=row.url,
            filename=row.filename,
            content=path.read_bytes(),
            adapter=adapter,
            task=task,
        )
        row.score = score.value
        row.reasoning = score.reasoning
        row.scored_by = score.scored_by
        row.instrument_classes = score.instrument_classes
        row.text_snippet = extracted.snippet
        row.page_count = extracted.page_count
        row.status = "skipped" if score.value < floors[row.source_id] else "pending"
        if row.status == "pending":
            queued += 1
        else:
            skipped += 1
        session.add(row)
        rescored += 1

    session.commit()
    return {
        "rescored": rescored,
        "queued": queued,
        "skipped": skipped,
        "cacheMissing": missing,
        "scoredBy": adapter.id if adapter is not None else "scope-taxonomy",
    }


@router.get("/candidates/{candidate_id}/download")
def download_candidate(
    candidate_id: str, session: Session = Depends(get_session)
) -> Response:
    """Serve the cached PDF so a reviewer can read before deciding."""
    row = session.get(CandidateTable, candidate_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Candidate not found")
    path = Path(row.cache_path) if row.cache_path else None
    if path is None or not path.exists():
        raise HTTPException(
            status_code=404,
            detail="Cached copy is no longer on disk.",
        )
    return Response(
        content=path.read_bytes(),
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'inline; filename="{row.filename}"'
        },
    )


def _record_decision(
    session: Session,
    row: CandidateTable,
    *,
    decision: str,
    reviewer: str,
    note: str,
) -> Candidate:
    """Apply one verdict: promote if approved, then log it as feedback."""
    row.status = decision
    row.reviewer = reviewer
    row.decision_note = note
    row.decided_at = datetime.now(timezone.utc)

    if decision == "approved":
        stored = promote_candidate(row.to_api(), row.cache_path)
        row.stored_path = stored
    else:
        row.stored_path = None

    session.add(row)
    candidate = row.to_api()
    _append_feedback_row(session, candidate)
    return candidate


def _append_feedback_row(session: Session, candidate: Candidate) -> None:
    """Record the verdict as a labelled row in the feedback dataset.

    Created on first use, and keyed by candidate id so changing your mind
    corrects the existing row rather than teaching the classifier both
    answers for the same document.
    """
    dataset_row = session.get(DatasetTable, FEEDBACK_DATASET_ID)
    if dataset_row is None:
        dataset_row = DatasetTable.from_api(
            Dataset(
                id=FEEDBACK_DATASET_ID,
                name="Spider relevance feedback",
                taskType=RELEVANCE_TASK_ID,
                sourceType="external",
                summary=(
                    "Analyst accept/reject decisions on crawled documents. "
                    "Fine-tune this to produce the relevance classifier the "
                    "spider scores candidates with."
                ),
                rowCount=0,
                rows=[],
                labelColumn="label",
                textColumn="excerpt",
                rationaleColumn="rationale",
                createdAt=datetime.now(timezone.utc),
            )
        )

    rows = [
        r for r in (dataset_row.rows or [])
        if r.get("candidateId") != candidate.id
    ]
    rows.append(candidate_feedback_row(candidate))
    dataset_row.rows = rows
    dataset_row.row_count = len(rows)
    session.add(dataset_row)


@router.post(
    "/candidates/{candidate_id}/decision",
    response_model=Candidate,
    response_model_by_alias=True,
)
def decide_candidate(
    candidate_id: str,
    payload: CandidateDecision,
    session: Session = Depends(get_session),
) -> Candidate:
    row = session.get(CandidateTable, candidate_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Candidate not found")
    candidate = _record_decision(
        session,
        row,
        decision=payload.decision,
        reviewer=payload.reviewer.strip() or "analyst",
        note=payload.note.strip(),
    )
    session.commit()
    return candidate


@router.post(
    "/candidates/decisions",
    response_model=list[Candidate],
    response_model_by_alias=True,
)
def decide_candidates(
    payload: BulkCandidateDecision, session: Session = Depends(get_session)
) -> list[Candidate]:
    """Decide a batch at once — the queue's 'reject all below X' control."""
    if not payload.candidate_ids:
        raise HTTPException(status_code=422, detail="No candidates supplied.")
    decided: list[Candidate] = []
    missing: list[str] = []
    for candidate_id in payload.candidate_ids:
        row = session.get(CandidateTable, candidate_id)
        if row is None:
            missing.append(candidate_id)
            continue
        decided.append(
            _record_decision(
                session,
                row,
                decision=payload.decision,
                reviewer=payload.reviewer.strip() or "analyst",
                note=payload.note.strip(),
            )
        )
    if not decided:
        raise HTTPException(
            status_code=404, detail=f"None of those candidates exist: {missing}"
        )
    session.commit()
    return decided
