"""Run a crawl in the background and file what it finds for review.

Mirrors the fine-tune runner: the API returns a queued CrawlRun row
immediately, this module drives the work on a thread, and progress is
written back to the same row so the frontend can follow along by polling.

The invariant worth stating plainly: this module never adds anything to a
dataset. It fetches, scores, and queues. Promotion happens only in the
review flow, when a person approves.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlmodel import Session, select

from app.db import engine
from app.models.adapter import AdapterTable
from app.models.crawl import (
    Candidate,
    CandidateTable,
    CrawlRunTable,
    CrawlSourceTable,
)
from app.models.task import TaskTable
from app.services import candidate_scorer
from app.services.spider import (
    CrawlLimits,
    Spider,
    SpiderError,
    private_hosts_allowed,
)

# Task id the relevance classifier trains under. An adapter declaring
# this task type is what upgrades scoring from heuristics to the
# reviewer-trained model.
RELEVANCE_TASK_ID = "spider_relevance"

CACHE_ROOT = (
    Path(__file__).resolve().parent.parent.parent / "data" / "crawl-cache"
)
# Approved documents land here — a plain folder a Document Handler node
# can be pointed at, which is the whole point of growing the corpus.
LIBRARY_ROOT = (
    Path(__file__).resolve().parent.parent.parent / "data" / "crawled-documents"
)

# The events list is a live log, not an archive; keep it bounded so the
# JSON column stays small on a long crawl.
_MAX_EVENTS = 300

# Cached bytes are what make "Open PDF" and re-scoring work, but at EU
# scale caching everything is untenable — one bank cost 300MB of code-of-
# conduct PDFs. Documents scoring far below the floor are dropped after
# scoring; near-misses are kept so a false negative stays recoverable and
# re-scorable when the taxonomy improves.
_CACHE_KEEP_RATIO = 0.5


def _append_event(
    run_id: str,
    kind: str,
    message: str,
    url: str | None,
    counters: dict[str, Any] | None = None,
) -> None:
    """Append one event, and refresh the live counters in the same write.

    The counters ride along with events because most of a crawl is
    fetching HTML that yields no document: updating progress only when
    something is found leaves the run looking frozen for minutes, which
    defeats the point of a page you follow along with.
    """
    with Session(engine) as session:
        row = session.get(CrawlRunTable, run_id)
        if row is None:
            return
        events = list(row.events or [])
        events.append(
            {
                "at": datetime.now(timezone.utc).isoformat(),
                "kind": kind,
                "message": message,
                "url": url,
            }
        )
        row.events = events[-_MAX_EVENTS:]
        for key, value in (counters or {}).items():
            if hasattr(row, key):
                setattr(row, key, value)
        session.add(row)
        session.commit()


def _update_run(run_id: str, **fields: Any) -> None:
    with Session(engine) as session:
        row = session.get(CrawlRunTable, run_id)
        if row is None:
            return
        for key, value in fields.items():
            if hasattr(row, key):
                setattr(row, key, value)
        session.add(row)
        session.commit()


def _stop_requested(run_id: str) -> bool:
    with Session(engine) as session:
        row = session.get(CrawlRunTable, run_id)
        return bool(row and row.stop_requested)


def _relevance_adapter() -> tuple[Any | None, Any | None]:
    """Newest usable relevance adapter and its task, if one is trained.

    Prefers published/validated over merely trained, then most recent —
    the same order of trust a reviewer would apply by hand.
    """
    rank = {"published": 0, "validated": 1, "trained": 2, "draft": 3}
    with Session(engine) as session:
        rows = session.exec(
            select(AdapterTable).where(AdapterTable.task_type == RELEVANCE_TASK_ID)
        ).all()
        usable = [r for r in rows if r.weights_path]
        if not usable:
            return None, None
        usable.sort(key=lambda r: (rank.get(r.status, 9), -r.created_at.timestamp()))
        adapter = usable[0].to_api()
        task_row = session.get(TaskTable, RELEVANCE_TASK_ID)
        task = task_row.to_api() if task_row is not None else None
        return adapter, task


def _known_hashes() -> set[str]:
    """Content hashes already queued or decided, from any previous run.

    Re-crawling a source shouldn't re-ask the analyst about documents
    they've already ruled on.
    """
    with Session(engine) as session:
        rows = session.exec(select(CandidateTable.content_hash)).all()
    return {r for r in rows if r}


def execute_crawl(run_id: str) -> None:
    """Drive one crawl to completion. Safe to call on a worker thread."""
    started = datetime.now(timezone.utc)
    try:
        with Session(engine) as session:
            run_row = session.get(CrawlRunTable, run_id)
            if run_row is None:
                return
            source_row = session.get(CrawlSourceTable, run_row.source_id)
            if source_row is None:
                raise SpiderError(
                    f"Source {run_row.source_id} no longer exists."
                )
            source = source_row.to_api()

        _update_run(run_id, status="running")
        _append_event(
            run_id,
            "start",
            f"Crawling {source.root_url} (depth {source.max_depth}, "
            f"max {source.max_pages} pages, {source.delay_seconds}s delay). "
            f"Allowed: {', '.join(source.allowed_domains)}.",
            source.root_url,
        )

        if private_hosts_allowed():
            _append_event(
                run_id,
                "blocked",
                "LORAFORGE_SPIDER_ALLOW_PRIVATE_HOSTS is set — the "
                "loopback/private-address guard is OFF for this crawl.",
                None,
            )

        adapter, task = _relevance_adapter()
        if adapter is not None:
            _append_event(
                run_id,
                "scorer",
                f"Scoring with relevance adapter {adapter.id} v{adapter.version}, "
                "trained on your earlier decisions.",
                None,
            )
        else:
            _append_event(
                run_id,
                "scorer",
                "No relevance adapter trained yet — scoring with heuristics. "
                "Review decisions here become its training data.",
                None,
            )

        seen_hashes = _known_hashes()
        CACHE_ROOT.mkdir(parents=True, exist_ok=True)

        # The spider reports progress through on_event, but it doesn't
        # exist yet when the callback is built — hence the holder.
        spider_ref: dict[str, Spider] = {}

        def _on_event(kind: str, message: str, url: str | None) -> None:
            sp = spider_ref.get("spider")
            counters = (
                {
                    "pages_visited": sp.stats.pages_visited,
                    "pages_queued": sp.stats.pages_queued,
                    "bytes_downloaded": sp.stats.bytes_downloaded,
                    "progress": min(
                        0.99, sp.stats.pages_visited / max(1, source.max_pages)
                    ),
                }
                if sp is not None
                else None
            )
            _append_event(run_id, kind, message, url, counters)

        spider = Spider(
            root_url=source.root_url,
            limits=CrawlLimits(
                allowed_domains=source.allowed_domains,
                max_depth=source.max_depth,
                max_pages=source.max_pages,
                delay_seconds=source.delay_seconds,
            ),
            on_event=_on_event,
            on_progress=lambda stats: _update_run(
                run_id,
                pages_visited=stats.pages_visited,
                pages_queued=stats.pages_queued,
                bytes_downloaded=stats.bytes_downloaded,
                progress=min(
                    0.99, stats.pages_visited / max(1, source.max_pages)
                ),
            ),
            should_stop=lambda: _stop_requested(run_id),
        )
        spider_ref["spider"] = spider

        found = 0
        skipped = 0
        for document in spider.crawl():
            digest = document.content_hash
            if digest in seen_hashes:
                _append_event(
                    run_id,
                    "duplicate",
                    "Already reviewed in an earlier run — skipped.",
                    document.url,
                )
                continue
            seen_hashes.add(digest)

            extracted, score = candidate_scorer.score_candidate(
                url=document.url,
                filename=document.filename,
                content=document.content,
                adapter=adapter,
                task=task,
            )

            cache_path = CACHE_ROOT / f"{digest}.pdf"
            try:
                cache_path.write_bytes(document.content)
            except OSError as exc:
                _append_event(
                    run_id,
                    "error",
                    f"Could not cache the document ({exc}); queued without a copy.",
                    document.url,
                )
                cache_path = None  # type: ignore[assignment]

            # Below the source's floor the document never reaches the
            # queue. It is still recorded (status "skipped") so a false
            # negative can be found and rescued — silently dropping
            # documents would make the queue untrustworthy.
            below_floor = score.value < source.relevance_floor
            # Well below the floor: keep the metadata, drop the bytes.
            # Done before the row is written so cache_path never records a
            # file that isn't there.
            if (
                below_floor
                and cache_path is not None
                and score.value < source.relevance_floor * _CACHE_KEEP_RATIO
            ):
                try:
                    cache_path.unlink()
                except OSError:
                    pass
                cache_path = None  # type: ignore[assignment]

            candidate = Candidate(
                id=f"cand_{uuid.uuid4().hex[:12]}",
                runId=run_id,
                sourceId=source.id,
                url=document.url,
                filename=document.filename,
                contentHash=digest,
                byteSize=document.byte_size,
                contentType=document.content_type,
                httpStatus=document.http_status,
                referrer=document.referrer,
                title=extracted.title,
                textSnippet=extracted.snippet,
                pageCount=extracted.page_count,
                score=score.value,
                reasoning=score.reasoning,
                scoredBy=score.scored_by,
                instrumentClasses=score.instrument_classes,
                status="skipped" if below_floor else "pending",
                fetchedAt=document.fetched_at,
            )
            with Session(engine) as session:
                session.add(
                    CandidateTable.from_api(
                        candidate,
                        cache_path=str(cache_path) if cache_path else None,
                    )
                )
                session.commit()

            if below_floor:
                skipped += 1
                _append_event(
                    run_id,
                    "skipped",
                    f"Below the {source.relevance_floor:.0%} relevance floor "
                    f"({score.value:.0%}) — {score.reasoning}",
                    document.url,
                )
            else:
                found += 1
            _update_run(
                run_id,
                candidates_found=found,
                pages_visited=spider.stats.pages_visited,
                pages_queued=spider.stats.pages_queued,
                bytes_downloaded=spider.stats.bytes_downloaded,
                progress=min(
                    0.99,
                    spider.stats.pages_visited / max(1, source.max_pages),
                ),
            )

        stopped = _stop_requested(run_id)
        _update_run(
            run_id,
            status="stopped" if stopped else "completed",
            progress=1.0,
            pages_visited=spider.stats.pages_visited,
            pages_queued=0,
            candidates_found=found,
            bytes_downloaded=spider.stats.bytes_downloaded,
            finished_at=datetime.now(timezone.utc),
        )
        _append_event(
            run_id,
            "stopped" if stopped else "done",
            (
                f"{'Stopped' if stopped else 'Finished'} after "
                f"{spider.stats.pages_visited} page(s). {found} document(s) "
                f"queued for your review"
                + (
                    f", {skipped} filed as below the relevance floor"
                    if skipped
                    else ""
                )
                + " — nothing has entered a dataset yet."
            ),
            None,
        )

    except SpiderError as exc:
        _update_run(
            run_id,
            status="failed",
            error=str(exc),
            finished_at=datetime.now(timezone.utc),
        )
        _append_event(run_id, "error", str(exc), None)
    except Exception as exc:  # pragma: no cover - defensive
        _update_run(
            run_id,
            status="failed",
            error=f"{type(exc).__name__}: {exc}",
            finished_at=datetime.now(timezone.utc),
        )
        _append_event(run_id, "error", f"Crawl failed: {exc}", None)
    finally:
        # started is only used for the failure path's timing context;
        # keeping the reference avoids a lint warning and documents intent.
        del started


def promote_candidate(candidate: Candidate, cache_path: str | None) -> str | None:
    """Copy an approved document into the crawled-documents library.

    Returns the stored path, or None when the cached bytes are gone (the
    candidate is still recorded as approved — losing the cache shouldn't
    silently revert a human decision).
    """
    if not cache_path:
        return None
    source = Path(cache_path)
    if not source.exists():
        return None
    LIBRARY_ROOT.mkdir(parents=True, exist_ok=True)

    stem = Path(candidate.filename).stem[:80] or "document"
    target = LIBRARY_ROOT / f"{stem}.pdf"
    # Collisions are real: two issuers both ship "final-terms.pdf".
    if target.exists():
        target = LIBRARY_ROOT / f"{stem}-{candidate.content_hash[:8]}.pdf"
    try:
        target.write_bytes(source.read_bytes())
    except OSError:
        return None
    return str(target)
