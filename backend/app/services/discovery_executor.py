"""Sweep institutions' websites for their debt-investor page.

One discovery run walks a set of institutions. For each, it crawls that
bank's own domain shallowly, scores every HTML page it sees, and keeps
the best few as candidate sources for review. It never registers a
source itself — approval is a human act, same as document promotion.

Shallow on purpose: the goal is to locate one page per bank, not to read
the site. A tight page budget per institution is what makes sweeping a
large universe feasible at all.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from sqlmodel import Session, select

from app.db import engine
from app.models.adapter import AdapterTable
from app.models.institution import (
    IR_RELEVANCE_TASK_ID,
    DiscoveryRunTable,
    InstitutionTable,
    SourceCandidateTable,
)
from app.models.task import TaskTable
from app.services import ir_page_scorer
from app.services.spider import (
    CrawlLimits,
    FetchedPage,
    Spider,
    SpiderError,
    normalise_domain,
)

_MAX_EVENTS = 400
# Keep only the strongest few pages per bank. A bank site has one debt-IR
# page, maybe two; queueing twenty near-misses per institution would make
# review impossible at scale.
_MAX_CANDIDATES_PER_INSTITUTION = 3


def _append_event(
    run_id: str,
    kind: str,
    message: str,
    url: str | None = None,
    counters: dict[str, Any] | None = None,
) -> None:
    with Session(engine) as session:
        row = session.get(DiscoveryRunTable, run_id)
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
        row = session.get(DiscoveryRunTable, run_id)
        if row is None:
            return
        for key, value in fields.items():
            if hasattr(row, key):
                setattr(row, key, value)
        session.add(row)
        session.commit()


def _stop_requested(run_id: str) -> bool:
    with Session(engine) as session:
        row = session.get(DiscoveryRunTable, run_id)
        return bool(row and row.stop_requested)


def _ir_adapter() -> tuple[Any | None, Any | None]:
    """Newest usable IR-page classifier, if one has been trained."""
    rank = {"published": 0, "validated": 1, "trained": 2, "draft": 3}
    with Session(engine) as session:
        rows = session.exec(
            select(AdapterTable).where(
                AdapterTable.task_type == IR_RELEVANCE_TASK_ID
            )
        ).all()
        usable = [r for r in rows if r.weights_path]
        if not usable:
            return None, None
        usable.sort(key=lambda r: (rank.get(r.status, 9), -r.created_at.timestamp()))
        task_row = session.get(TaskTable, IR_RELEVANCE_TASK_ID)
        return usable[0].to_api(), (
            task_row.to_api() if task_row is not None else None
        )


# Paths banks commonly put investor relations behind. Tried when the
# bare domain gives us nothing — many bank homepages answer 403/503 to a
# crawler, or don't exist at the apex at all, and a single failed fetch
# would otherwise write the whole institution off.
# Substrings that make a link worth following before anything else.
_PRIORITY_HINTS = (
    "investor", "investisseur", "investitori", "inversor", "belegger",
    "inwestor", "debt", "bond", "anleih", "obligat", "emission", "emisi",
    "funding", "prospekt", "prospectus", "prospetto", "folleto",
    "fixed-income", "schuldverschreib", "kapitalmarkt", "aktionaer",
    "accionista", "creditor", "glaeubiger",
)


def _is_priority_link(url: str) -> bool:
    lowered = url.lower()
    return any(hint in lowered for hint in _PRIORITY_HINTS)


_IR_PATH_GUESSES = (
    "/investor-relations",
    "/investors",
    "/en/investor-relations",
    "/en/investors",
    "/about-us/investor-relations",
)


def _start_urls(institution: Any) -> list[str]:
    """Ordered entry points to try for one institution.

    An explicit seed wins outright. Otherwise try the apex, then the www
    host, then the usual IR paths — stopping at the first that actually
    returns pages.
    """
    if institution.seed_url:
        return [institution.seed_url]
    domain = institution.domain
    if not domain:
        return []

    hosts = [domain]
    if not domain.startswith("www."):
        hosts.append(f"www.{domain}")

    urls = [f"https://{h}/" for h in hosts]
    for host in hosts:
        urls.extend(f"https://{host}{path}" for path in _IR_PATH_GUESSES)
    return urls


def fetch_and_score_page(
    url: str, *, adapter: Any | None = None, task: Any | None = None
) -> tuple[Any | None, Any | None]:
    """Fetch one page and score it, reusing the spider's guarantees.

    A one-page, zero-depth crawl rather than a bare HTTP call, so an
    analyst-supplied URL still goes through robots.txt, the private-
    address refusal, and the politeness delay — a correction shouldn't be
    a way around the containment rules.
    """
    from urllib.parse import urlparse

    host = normalise_domain(urlparse(url).netloc)
    if not host:
        return None, None

    captured: list[FetchedPage] = []
    spider = Spider(
        root_url=url,
        limits=CrawlLimits(
            allowed_domains=[host], max_depth=0, max_pages=1, delay_seconds=0.5
        ),
        on_page=captured.append,
    )
    for _ in spider.crawl():
        pass
    if not captured:
        return None, None
    page = captured[0]
    return page, ir_page_scorer.score_page(page, adapter=adapter, task=task)


def execute_discovery(
    run_id: str,
    institution_ids: list[str],
    *,
    max_pages_per_site: int,
    max_depth: int,
    relevance_floor: float,
) -> None:
    """Drive one discovery sweep. Safe to call on a worker thread."""
    try:
        _update_run(run_id, status="running")
        adapter, task = _ir_adapter()
        _append_event(
            run_id,
            "scorer",
            (
                f"Ranking pages with {adapter.id} v{adapter.version}, trained on "
                "your earlier decisions."
                if adapter is not None
                else "No IR-page classifier trained yet — ranking with "
                "heuristics. Your decisions here become its training data."
            ),
        )

        with Session(engine) as session:
            rows = [
                session.get(InstitutionTable, iid) for iid in institution_ids
            ]
            institutions = [r.to_api() for r in rows if r is not None]

        total = len(institutions)
        _update_run(run_id, institutions_total=total)
        _append_event(
            run_id,
            "start",
            f"Sweeping {total} institution(s), up to {max_pages_per_site} "
            f"pages each at depth {max_depth}.",
        )

        done = 0
        found_total = 0
        pages_total = 0

        for institution in institutions:
            if _stop_requested(run_id):
                _append_event(run_id, "stopped", "Stop requested — winding down.")
                break

            starts = _start_urls(institution)
            if not starts:
                done += 1
                _append_event(
                    run_id,
                    "unresolved",
                    f"{institution.name}: no domain on record — skipped.",
                    counters={"institutions_done": done},
                )
                continue

            host = normalise_domain(institution.domain or starts[0])
            best: list[tuple[float, FetchedPage, Any]] = []

            def _judge(page: FetchedPage) -> None:
                score = ir_page_scorer.score_page(page, adapter=adapter, task=task)
                if score.value <= 0:
                    return
                best.append((score.value, page, score))

            try:
                # One crawl, seeded with the homepage *and* the likely IR
                # paths. Breadth-first from the homepage alone routinely
                # spends the whole page budget on navigation without ever
                # reaching /investor-relations, and a homepage that answers
                # 503 to crawlers would otherwise sink the whole bank.
                spider = Spider(
                    root_url=starts[0],
                    extra_seeds=starts[1:],
                    limits=CrawlLimits(
                        allowed_domains=[host],
                        max_depth=max_depth,
                        max_pages=max_pages_per_site,
                        delay_seconds=1.0,
                    ),
                    on_event=lambda kind, message, url: (
                        _append_event(run_id, kind, message, url)
                        if kind in ("limit", "blocked")
                        else None
                    ),
                    on_page=_judge,
                    prioritise=_is_priority_link,
                    should_stop=lambda: _stop_requested(run_id),
                )
                # The document generator is drained but ignored: this pass
                # judges pages; PDFs are the document crawler's job.
                for _ in spider.crawl():
                    pass
                visited = spider.stats.pages_visited
                pages_total += visited
                if spider.stats.pages_ok == 0:
                    _append_event(
                        run_id,
                        "error",
                        f"{institution.name}: no entry point returned readable "
                        f"HTML ({len(starts)} tried, {visited} fetched). "
                        "Site likely blocks crawlers.",
                        starts[0],
                    )
            except SpiderError as exc:
                done += 1
                _append_event(
                    run_id,
                    "error",
                    f"{institution.name}: {exc}",
                    counters={"institutions_done": done},
                )
                continue
            except Exception as exc:  # pragma: no cover - network variance
                done += 1
                _append_event(
                    run_id,
                    "error",
                    f"{institution.name}: {type(exc).__name__}: {exc}",
                    counters={"institutions_done": done},
                )
                continue

            best.sort(key=lambda item: -item[0])
            kept = [b for b in best if b[0] >= relevance_floor][
                :_MAX_CANDIDATES_PER_INSTITUTION
            ]

            with Session(engine) as session:
                for value, page, score in kept:
                    session.add(
                        SourceCandidateTable(
                            id=f"srcc_{uuid.uuid4().hex[:12]}",
                            discovery_run_id=run_id,
                            institution_id=institution.id,
                            institution_name=institution.name,
                            url=page.url,
                            title=page.title,
                            score=value,
                            reasoning=score.reasoning,
                            scored_by=score.scored_by,
                            signals=score.signals,
                            pdf_link_count=len(page.pdf_links()),
                            text_snippet=page.text[:1200],
                            status="pending",
                            found_at=datetime.now(timezone.utc),
                        )
                    )
                session.commit()

            found_total += len(kept)
            done += 1
            if kept:
                _append_event(
                    run_id,
                    "candidate",
                    f"{institution.name}: {len(kept)} candidate page(s), best "
                    f"{kept[0][0]:.0%} — {kept[0][1].url}",
                    kept[0][1].url,
                    counters={
                        "institutions_done": done,
                        "candidates_found": found_total,
                        "pages_visited": pages_total,
                        "progress": done / max(1, total),
                    },
                )
            else:
                _append_event(
                    run_id,
                    "empty",
                    f"{institution.name}: nothing above the "
                    f"{relevance_floor:.0%} floor in {visited} page(s).",
                    counters={
                        "institutions_done": done,
                        "pages_visited": pages_total,
                        "progress": done / max(1, total),
                    },
                )

        stopped = _stop_requested(run_id)
        _update_run(
            run_id,
            status="stopped" if stopped else "completed",
            progress=1.0,
            institutions_done=done,
            candidates_found=found_total,
            pages_visited=pages_total,
            finished_at=datetime.now(timezone.utc),
        )
        _append_event(
            run_id,
            "done",
            f"{'Stopped' if stopped else 'Finished'}: {done}/{total} institution(s), "
            f"{found_total} candidate page(s) awaiting your review. No source has "
            "been registered yet.",
        )

    except Exception as exc:  # pragma: no cover - defensive
        _update_run(
            run_id,
            status="failed",
            error=f"{type(exc).__name__}: {exc}",
            finished_at=datetime.now(timezone.utc),
        )
        _append_event(run_id, "error", f"Discovery failed: {exc}")
