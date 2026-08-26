"""Institution registry and the source-discovery review loop.

Import the bank universe, sweep those banks' websites for their
debt-investor page, and review what the sweep proposes. Approving a
candidate registers it as a CrawlSource, which is what the document
crawler then works from.
"""
import re
import threading
import uuid
from datetime import datetime, timezone
from typing import Any, Literal
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from pydantic import Field as PydanticField
from sqlmodel import Session, select

from app.db import get_session
from app.models.crawl import CrawlSource, CrawlSourceTable
from app.models.dataset import Dataset, DatasetTable
from app.models.institution import (
    IR_FEEDBACK_DATASET_ID,
    IR_RELEVANCE_TASK_ID,
    DiscoveryRun,
    DiscoveryRunCreate,
    DiscoveryRunTable,
    Institution,
    InstitutionImport,
    InstitutionTable,
    SourceCandidate,
    SourceCandidateDecision,
    SourceCandidateTable,
    ir_feedback_row,
)
from app.services.discovery_executor import execute_discovery
from app.services.spider import normalise_domain

router = APIRouter(prefix="/discovery", tags=["discovery"])


# ---- institutions ---------------------------------------------------------


@router.get(
    "/institutions", response_model=list[Institution], response_model_by_alias=True
)
def list_institutions(
    resolved: bool | None = None, session: Session = Depends(get_session)
) -> list[Institution]:
    rows = session.exec(select(InstitutionTable)).all()
    out = [row.to_api() for row in rows]
    if resolved is True:
        out = [i for i in out if i.domain]
    elif resolved is False:
        out = [i for i in out if not i.domain]
    return sorted(out, key=lambda i: i.name.lower())


# Path words that describe the *page*, not the issuer. Stripped when
# deriving a name so ".../debt-securities-ing-groep-nv" yields
# "Ing Groep Nv" rather than the whole slug.
_GENERIC_PATH_WORDS = {
    "about", "and", "capital", "credit", "debt", "en", "fixed", "funding",
    "income", "information", "investor", "investors", "nl", "of", "our",
    "ratings", "relations", "securities", "the", "us",
}


def _derive_name(seed_url: str, domain: str) -> str:
    """Best-effort issuer name from a seed URL.

    Two issuers routinely share one website — a holding company and its
    bank subsidiary — and for MREL that distinction is the whole point.
    The final path segment usually carries it ("...-ing-groep-nv"), so
    prefer that over the bare domain when it says something.
    """
    core = re.sub(r"^www\.", "", domain).split(".")[0] if domain else ""
    segment = ""
    if seed_url:
        parts = [p for p in urlparse(seed_url).path.split("/") if p]
        segment = parts[-1] if parts else ""

    words = [w for w in re.split(r"[-_]+", segment.lower()) if w]
    kept = [w for w in words if w not in _GENERIC_PATH_WORDS]
    # Only trust the segment when it actually names the issuer.
    if core and kept and core in kept:
        return " ".join(kept).title()
    return (core.replace("-", " ").title() or domain) if core else domain


@router.post(
    "/institutions/import",
    response_model=list[Institution],
    response_model_by_alias=True,
    status_code=status.HTTP_201_CREATED,
)
def import_institutions(
    payload: InstitutionImport, session: Session = Depends(get_session)
) -> list[Institution]:
    """Bulk-import the universe.

    Accepts one URL per line (a hand-curated seed list) or
    `name,country,domain` rows. A row without a domain is still imported
    — an unresolved institution is a known gap in coverage, and silently
    dropping it would make the registry look more complete than it is.

    Existing institutions are matched on domain and updated rather than
    duplicated.
    """
    created: list[Institution] = []
    rows = session.exec(select(InstitutionTable)).all()
    # Two keys, because one website can host two issuers. A URL line
    # identifies a specific page and is matched on that; a name/domain
    # row has nothing finer to go on and is matched on domain + name.
    by_seed = {row.seed_url: row for row in rows if row.seed_url}
    by_domain_name = {
        (row.domain, row.name.lower()): row for row in rows if row.domain
    }

    for raw in payload.text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue

        name = country = domain = seed_url = ""
        if line.lower().startswith(("http://", "https://")):
            seed_url = line
            domain = normalise_domain(urlparse(line).netloc)
            name = _derive_name(seed_url, domain)
        else:
            parts = [p.strip() for p in line.split(",")]
            name = parts[0] if parts else ""
            country = parts[1] if len(parts) > 1 else payload.default_country
            if len(parts) > 2 and parts[2]:
                domain = normalise_domain(parts[2])
            if not name:
                continue

        country = country or payload.default_country

        existing = None
        if seed_url and seed_url in by_seed:
            existing = by_seed[seed_url]
        elif not seed_url and domain:
            existing = by_domain_name.get((domain, name.lower()))
        if existing is not None:
            existing.country = country or existing.country
            session.add(existing)
            created.append(existing.to_api())
            continue

        row = InstitutionTable(
            id=f"inst_{uuid.uuid4().hex[:10]}",
            name=name,
            country=country,
            domain=domain or None,
            seed_url=seed_url or None,
            created_at=datetime.now(timezone.utc),
        )
        session.add(row)
        if seed_url:
            by_seed[seed_url] = row
        if domain:
            by_domain_name[(domain, name.lower())] = row
        created.append(row.to_api())

    session.commit()
    return created


@router.delete(
    "/institutions/{institution_id}", status_code=status.HTTP_204_NO_CONTENT
)
def delete_institution(
    institution_id: str, session: Session = Depends(get_session)
) -> None:
    row = session.get(InstitutionTable, institution_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Institution not found")
    session.delete(row)
    session.commit()


# ---- discovery runs -------------------------------------------------------


@router.get("/runs", response_model=list[DiscoveryRun], response_model_by_alias=True)
def list_discovery_runs(
    session: Session = Depends(get_session),
) -> list[DiscoveryRun]:
    rows = session.exec(select(DiscoveryRunTable)).all()
    return [row.to_api() for row in rows]


@router.get(
    "/runs/{run_id}", response_model=DiscoveryRun, response_model_by_alias=True
)
def get_discovery_run(
    run_id: str, session: Session = Depends(get_session)
) -> DiscoveryRun:
    row = session.get(DiscoveryRunTable, run_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Discovery run not found")
    return row.to_api()


@router.post(
    "/runs",
    response_model=DiscoveryRun,
    response_model_by_alias=True,
    status_code=status.HTTP_201_CREATED,
)
def start_discovery(
    payload: DiscoveryRunCreate, session: Session = Depends(get_session)
) -> DiscoveryRun:
    active = session.exec(
        select(DiscoveryRunTable).where(
            DiscoveryRunTable.status.in_(("queued", "running"))  # type: ignore[attr-defined]
        )
    ).first()
    if active is not None:
        raise HTTPException(
            status_code=409,
            detail=f"A discovery sweep is already {active.status} ({active.id}).",
        )

    if payload.institution_ids:
        ids = payload.institution_ids
    else:
        # Default: every resolved institution that hasn't got a source yet.
        ids = [
            row.id
            for row in session.exec(select(InstitutionTable)).all()
            if (row.domain or row.seed_url) and not row.source_id
        ]
    if not ids:
        raise HTTPException(
            status_code=409,
            detail=(
                "Nothing to sweep — import institutions with a domain first, "
                "or all of them already have an approved source."
            ),
        )

    run = DiscoveryRun(
        id=f"disc_{uuid.uuid4().hex[:12]}",
        status="queued",
        institutionsTotal=len(ids),
        startedAt=datetime.now(timezone.utc),
    )
    session.add(
        DiscoveryRunTable(
            id=run.id,
            status=run.status,
            institutions_total=len(ids),
            started_at=run.started_at,
            events=[],
        )
    )
    session.commit()

    threading.Thread(
        target=execute_discovery,
        args=(run.id, ids),
        kwargs={
            "max_pages_per_site": max(1, min(200, payload.max_pages_per_site)),
            "max_depth": max(0, min(4, payload.max_depth)),
            "relevance_floor": max(0.0, min(0.95, payload.relevance_floor)),
        },
        daemon=True,
        name=f"discovery-{run.id}",
    ).start()
    return run


@router.post(
    "/runs/{run_id}/stop",
    response_model=DiscoveryRun,
    response_model_by_alias=True,
)
def stop_discovery(
    run_id: str, session: Session = Depends(get_session)
) -> DiscoveryRun:
    row = session.get(DiscoveryRunTable, run_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Discovery run not found")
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
def delete_discovery_run(
    run_id: str, session: Session = Depends(get_session)
) -> None:
    row = session.get(DiscoveryRunTable, run_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Discovery run not found")
    if row.status in ("queued", "running"):
        raise HTTPException(status_code=409, detail="Stop the sweep first.")
    for cand in session.exec(
        select(SourceCandidateTable).where(
            SourceCandidateTable.discovery_run_id == run_id
        )
    ).all():
        session.delete(cand)
    session.delete(row)
    session.commit()


# ---- candidate sources ----------------------------------------------------


@router.get(
    "/candidates",
    response_model=list[SourceCandidate],
    response_model_by_alias=True,
)
def list_source_candidates(
    runId: str | None = None,
    status: str | None = None,
    session: Session = Depends(get_session),
) -> list[SourceCandidate]:
    query = select(SourceCandidateTable)
    if runId:
        query = query.where(SourceCandidateTable.discovery_run_id == runId)
    if status:
        query = query.where(SourceCandidateTable.status == status)
    rows = session.exec(query).all()
    return sorted(
        (row.to_api() for row in rows), key=lambda c: c.score, reverse=True
    )


def _append_ir_feedback(session: Session, candidate: SourceCandidate) -> None:
    """Record the verdict as labelled training data for the IR classifier."""
    dataset_row = session.get(DatasetTable, IR_FEEDBACK_DATASET_ID)
    if dataset_row is None:
        dataset_row = DatasetTable.from_api(
            Dataset(
                id=IR_FEEDBACK_DATASET_ID,
                name="Debt-IR page relevance feedback",
                taskType=IR_RELEVANCE_TASK_ID,
                sourceType="external",
                summary=(
                    "Analyst decisions on pages proposed as bank debt-investor "
                    "sources. Fine-tune this to produce the classifier that "
                    "ranks future discovery sweeps."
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
        r for r in (dataset_row.rows or []) if r.get("candidateId") != candidate.id
    ]
    rows.append(ir_feedback_row(candidate))
    dataset_row.rows = rows
    dataset_row.row_count = len(rows)
    session.add(dataset_row)


@router.post("/candidates/rescore")
def rescore_source_candidates(
    runId: str | None = None, session: Session = Depends(get_session)
) -> dict[str, Any]:
    """Re-score undecided candidate pages against the current signals.

    Rebuilt from what was stored at sweep time — URL, title, opening text
    and the PDF-link count, which is all the scorer reads. Cheaper than
    re-crawling every bank when the signal set changes, and it leaves
    decided candidates alone: those are human verdicts.
    """
    from datetime import datetime as _dt

    from app.services import ir_page_scorer
    from app.services.spider import FetchedPage

    adapter, task = _ir_adapter_for_rescore()

    query = select(SourceCandidateTable).where(
        SourceCandidateTable.status == "pending"
    )
    if runId:
        query = query.where(SourceCandidateTable.discovery_run_id == runId)
    rows = session.exec(query).all()

    changed = 0
    for row in rows:
        page = FetchedPage(
            url=row.url,
            title=row.title or "",
            text=row.text_snippet or "",
            # Only the count is read, so synthetic entries are faithful.
            links=[f"{row.url}/doc{i}.pdf" for i in range(row.pdf_link_count)],
            http_status=200,
            fetched_at=_dt.now(timezone.utc),
        )
        score = ir_page_scorer.score_page(page, adapter=adapter, task=task)
        if abs(score.value - row.score) > 0.001:
            changed += 1
        row.score = score.value
        row.reasoning = score.reasoning
        row.scored_by = score.scored_by
        row.signals = score.signals
        session.add(row)

    session.commit()
    return {"rescored": len(rows), "changed": changed}


def _ir_adapter_for_rescore():
    from app.services.discovery_executor import _ir_adapter

    return _ir_adapter()


class BulkSourceDecision(BaseModel):
    """Decide many candidate pages at once."""

    candidate_ids: list[str] = PydanticField(alias="candidateIds")
    decision: Literal["approved", "rejected"]
    reviewer: str = "analyst"
    note: str = ""
    max_depth: int = PydanticField(default=2, alias="maxDepth")
    max_pages: int = PydanticField(default=300, alias="maxPages")

    model_config = {"populate_by_name": True}


@router.post("/candidates/decide")
def decide_source_candidates(
    payload: BulkSourceDecision, session: Session = Depends(get_session)
) -> dict[str, Any]:
    """Apply one verdict to many candidate pages.

    Sweeping the EU produces one queue with a hundred-plus entries, most
    of which are near-misses for a bank whose real page is also in the
    list. Deciding them one at a time is the bottleneck, not the judging.
    """
    if not payload.candidate_ids:
        raise HTTPException(status_code=422, detail="No candidates supplied.")

    reviewer = payload.reviewer.strip() or "analyst"
    decided = 0
    created_sources = 0
    for candidate_id in payload.candidate_ids:
        row = session.get(SourceCandidateTable, candidate_id)
        if row is None:
            continue
        before = row.created_source_id
        _apply_source_decision(
            session,
            row,
            decision=payload.decision,
            reviewer=reviewer,
            note=payload.note.strip(),
            max_depth=payload.max_depth,
            max_pages=payload.max_pages,
        )
        decided += 1
        if row.created_source_id and not before:
            created_sources += 1

    if decided == 0:
        raise HTTPException(status_code=404, detail="None of those exist.")
    session.commit()
    return {
        "decided": decided,
        "decision": payload.decision,
        "sourcesCreated": created_sources,
    }


def _apply_source_decision(
    session: Session,
    row: SourceCandidateTable,
    *,
    decision: str,
    reviewer: str,
    note: str,
    max_depth: int,
    max_pages: int,
) -> None:
    """Record one verdict, registering a CrawlSource on approval.

    The allowlist is pinned to the page's own host: discovery finding a
    page does not widen what the document crawler may reach.
    """
    row.status = decision
    row.reviewer = reviewer
    row.decision_note = note
    row.decided_at = datetime.now(timezone.utc)

    if decision == "approved" and not row.created_source_id:
        host = normalise_domain(urlparse(row.url).netloc)
        source = CrawlSource(
            id=f"src_{uuid.uuid4().hex[:10]}",
            name=row.institution_name,
            rootUrl=row.url,
            allowedDomains=[host],
            maxDepth=max(0, min(6, max_depth)),
            maxPages=max(1, min(2000, max_pages)),
            delaySeconds=1.0,
            relevanceFloor=0.25,
            enabled=True,
            notes=f"Discovered and approved by {reviewer}.",
            createdAt=datetime.now(timezone.utc),
        )
        session.add(CrawlSourceTable.from_api(source))
        row.created_source_id = source.id

        institution = session.get(InstitutionTable, row.institution_id)
        if institution is not None:
            institution.source_id = source.id
            session.add(institution)

    session.add(row)
    _append_ir_feedback(session, row.to_api())


@router.post(
    "/candidates/{candidate_id}/decision",
    response_model=SourceCandidate,
    response_model_by_alias=True,
)
def decide_source_candidate(
    candidate_id: str,
    payload: SourceCandidateDecision,
    session: Session = Depends(get_session),
) -> SourceCandidate:
    """Approve a page into the source registry, or reject it.

    Approving creates the CrawlSource the document crawler will use, with
    the allowlist pinned to that page's own host — discovery finding a
    page does not widen what the crawler may reach.
    """
    row = session.get(SourceCandidateTable, candidate_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Candidate not found")

    _apply_source_decision(
        session,
        row,
        decision=payload.decision,
        reviewer=payload.reviewer.strip() or "analyst",
        note=payload.note.strip(),
        max_depth=payload.max_depth,
        max_pages=payload.max_pages,
    )
    session.commit()
    session.refresh(row)
    return row.to_api()
