"""Polite, allowlisted web spider for discovering prospectus PDFs.

This is the one part of LoRA Forge that reaches outside the machine, so
it is deliberately hemmed in:

  * every URL must be inside the source's allowed-domain list;
  * robots.txt is fetched per host and honoured (a disallow is final);
  * one request per host at a time, never faster than the source's
    delay (floored at `_MIN_DELAY_SECONDS` regardless of configuration);
  * hosts resolving to loopback/private/link-local addresses are refused,
    so an allowlisted name can't be pointed at the local network;
  * depth, page count, response size, and total runtime are all capped;
  * the User-Agent identifies the tool and the run.

Nothing here decides what is worth keeping — it fetches and describes.
Relevance scoring lives in candidate_scorer, and the verdict is a
human's.
"""
from __future__ import annotations

import hashlib
import ipaddress
import os
import re
import socket
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Callable, Iterable
from urllib.parse import urljoin, urlparse, urldefrag
from urllib.robotparser import RobotFileParser

import httpx

USER_AGENT = "LoRAForge-Spider/0.1 (local-first regulatory document discovery)"

# Politeness floor. A source can ask for a longer delay but not a shorter
# one — misconfiguration shouldn't turn this into a hammer.
_MIN_DELAY_SECONDS = 0.5
_REQUEST_TIMEOUT_SECONDS = 20.0
# Prospectuses are large, but nothing legitimate here is 100MB.
_MAX_DOCUMENT_BYTES = 40 * 1024 * 1024
_MAX_HTML_BYTES = 4 * 1024 * 1024
# Whole-run wall-clock ceiling, so a pathological site can't crawl forever.
_MAX_RUN_SECONDS = 30 * 60

_DOCUMENT_CONTENT_TYPES = ("application/pdf", "application/x-pdf")
_HTML_CONTENT_TYPES = ("text/html", "application/xhtml+xml")


class SpiderError(Exception):
    """Raised for configuration the spider refuses to act on."""


@dataclass
class FetchedDocument:
    """A document the spider pulled down, before anyone has judged it."""

    url: str
    referrer: str | None
    filename: str
    content: bytes
    content_type: str
    http_status: int
    fetched_at: datetime

    @property
    def content_hash(self) -> str:
        return hashlib.sha256(self.content).hexdigest()

    @property
    def byte_size(self) -> int:
        return len(self.content)


@dataclass
class FetchedPage:
    """An HTML page, as source discovery sees it.

    `links` is absolute and de-fragmented; the count of PDF links on a
    page turns out to be one of the better signals that it is a debt-IR
    index rather than a marketing page.
    """

    url: str
    title: str
    text: str
    links: list[str]
    http_status: int
    fetched_at: datetime

    def pdf_links(self) -> list[str]:
        return [u for u in self.links if urlparse(u).path.lower().endswith(".pdf")]


@dataclass
class CrawlLimits:
    allowed_domains: list[str]
    max_depth: int = 2
    max_pages: int = 100
    delay_seconds: float = 1.0

    def effective_delay(self) -> float:
        return max(_MIN_DELAY_SECONDS, float(self.delay_seconds or 0))


@dataclass
class CrawlStats:
    pages_visited: int = 0
    # Pages that actually returned parseable HTML. A 503 bot-block still
    # counts as visited, so "did this entry point work?" has to be asked
    # of this counter, not that one.
    pages_ok: int = 0
    pages_queued: int = 0
    documents_found: int = 0
    bytes_downloaded: int = 0
    skipped: list[str] = field(default_factory=list)


class _LinkExtractor(HTMLParser):
    """Pulls hrefs and the page title out of HTML.

    stdlib rather than BeautifulSoup on purpose — link extraction is the
    only parsing needed here, and a local-first tool shouldn't grow a
    dependency for it.
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[str] = []
        self.title: str = ""
        self._in_title = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "title":
            self._in_title = True
            return
        if tag != "a":
            return
        for name, value in attrs:
            if name == "href" and value:
                self.links.append(value)

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._in_title and len(self.title) < 300:
            self.title += data.strip()


_SCRIPT_RE = re.compile(rb"<script[^>]*>.*?</script>", re.I | re.S)
_STYLE_RE = re.compile(rb"<style[^>]*>.*?</style>", re.I | re.S)
_TAG_RE = re.compile(rb"<[^>]+>")


def _visible_text(body: bytes, limit: int = 20000) -> str:
    """Strip tags for keyword scoring. Crude on purpose — good enough to
    tell a debt-IR index from a careers page, with no new dependency."""
    cleaned = _STYLE_RE.sub(b" ", _SCRIPT_RE.sub(b" ", body))
    text = _TAG_RE.sub(b" ", cleaned).decode("utf-8", errors="replace")
    return re.sub(r"\s+", " ", text).strip()[:limit]


def normalise_domain(value: str) -> str:
    """Reduce a user-typed domain or URL to a bare lowercase host."""
    text = (value or "").strip().lower()
    if not text:
        return ""
    if "://" in text:
        text = urlparse(text).netloc
    # Drop any port and userinfo the user may have pasted in.
    text = text.split("@")[-1].split(":")[0]
    return text.strip().strip(".")


def default_allowed_domains(root_url: str) -> list[str]:
    host = normalise_domain(root_url)
    return [host] if host else []


def is_host_allowed(host: str, allowed: Iterable[str]) -> bool:
    """Exact host match, or a subdomain of an allowed host.

    Suffix matching is anchored on a dot so "evil-example.com" can't
    slip past an allowlist entry of "example.com".
    """
    host = normalise_domain(host)
    if not host:
        return False
    for entry in allowed:
        allowed_host = normalise_domain(entry)
        if not allowed_host:
            continue
        if host == allowed_host or host.endswith("." + allowed_host):
            return True
    return False


def private_hosts_allowed() -> bool:
    """Whether the loopback/private-address guard is deliberately off.

    Set LORAFORGE_SPIDER_ALLOW_PRIVATE_HOSTS=1 to crawl a fixture site on
    localhost — useful for demoing or testing the spider without touching
    the public internet. Off by default, and the crawl log says loudly
    when it's on, because it removes the protection that stops a typo'd
    allowlist entry from probing the analyst's own network.
    """
    return os.environ.get("LORAFORGE_SPIDER_ALLOW_PRIVATE_HOSTS", "").strip() in (
        "1",
        "true",
        "yes",
    )


def _is_public_host(host: str) -> bool:
    """Refuse hosts that resolve into private or loopback space.

    An allowlisted name whose DNS points at 127.0.0.1 or 10.x would
    otherwise turn the crawler into a probe of the analyst's own network.
    """
    if not host:
        return False
    if private_hosts_allowed():
        return True
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return False
    for info in infos:
        address = info[4][0]
        try:
            ip = ipaddress.ip_address(address)
        except ValueError:
            return False
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_reserved
            or ip.is_multicast
            or ip.is_unspecified
        ):
            return False
    return True


def _looks_like_document(url: str, content_type: str) -> bool:
    if any(ct in content_type for ct in _DOCUMENT_CONTENT_TYPES):
        return True
    return urlparse(url).path.lower().endswith(".pdf")


def _filename_for(url: str) -> str:
    path = urlparse(url).path
    name = Path(path).name or "document.pdf"
    if not name.lower().endswith(".pdf"):
        name = f"{name}.pdf" if "." not in name else name
    # Keep it filesystem-safe; the URL is preserved separately anyway.
    safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in name)
    return safe[:120] or "document.pdf"


class Spider:
    """Breadth-first crawler over one source's allowed domains."""

    def __init__(
        self,
        *,
        root_url: str,
        limits: CrawlLimits,
        extra_seeds: Iterable[str] | None = None,
        on_event: Callable[[str, str, str | None], None] | None = None,
        on_progress: Callable[["CrawlStats"], None] | None = None,
        on_page: Callable[["FetchedPage"], None] | None = None,
        prioritise: Callable[[str], bool] | None = None,
        should_stop: Callable[[], bool] | None = None,
    ) -> None:
        parsed = urlparse(root_url)
        if parsed.scheme not in ("http", "https"):
            raise SpiderError(
                f"Root URL must be http or https, got {parsed.scheme!r}."
            )
        if not parsed.netloc:
            raise SpiderError("Root URL has no host.")
        if not is_host_allowed(parsed.netloc, limits.allowed_domains):
            raise SpiderError(
                f"Root URL host {parsed.netloc!r} is not in the allowed "
                "domain list — add it before crawling."
            )

        self.root_url = root_url
        # Additional depth-0 entry points, crawled in the same pass. Source
        # discovery seeds the likely IR paths alongside the homepage: a
        # breadth-first walk from the homepage alone often spends its whole
        # page budget on nav links without ever reaching /investor-relations.
        self.extra_seeds = [u for u in (extra_seeds or []) if u]
        self.limits = limits
        self._on_event = on_event or (lambda kind, message, url: None)
        # Called after every page, event or not. Most pages produce no
        # event at all (nothing new linked, no document), so progress
        # reported only through events leaves a working crawl looking
        # frozen.
        self._on_progress = on_progress or (lambda stats: None)
        # Handed every HTML page fetched. The document crawler ignores
        # pages (it wants PDFs); source discovery judges the pages
        # themselves and ignores the PDFs.
        self._on_page = on_page or (lambda page: None)
        # Links this returns True for jump the queue. A bank site links
        # dozens of product pages from its homepage; a fixed page budget
        # spent breadth-first rarely reaches the investor section at all.
        self._prioritise = prioritise or (lambda url: False)
        self._should_stop = should_stop or (lambda: False)
        self.stats = CrawlStats()

        self._robots: dict[str, RobotFileParser | None] = {}
        self._last_request_at: dict[str, float] = {}
        self._seen_urls: set[str] = set()
        self._seen_hashes: set[str] = set()
        self._host_checked: dict[str, bool] = {}

    # -- politeness ---------------------------------------------------

    def _event(self, kind: str, message: str, url: str | None = None) -> None:
        self._on_event(kind, message, url)

    def _robots_for(self, netloc: str, scheme: str) -> RobotFileParser | None:
        """Fetch and cache robots.txt for one origin.

        Keyed on the full netloc, port included: robots.txt is per-origin,
        and stripping the port would send us to the wrong server.
        """
        if netloc in self._robots:
            return self._robots[netloc]
        parser = RobotFileParser()
        robots_url = f"{scheme}://{netloc}/robots.txt"
        try:
            with httpx.Client(
                timeout=_REQUEST_TIMEOUT_SECONDS,
                headers={"User-Agent": USER_AGENT},
                follow_redirects=True,
            ) as client:
                response = client.get(robots_url)
            if response.status_code >= 400:
                # No robots.txt is an allow, per convention.
                parser.parse([])
            else:
                parser.parse(response.text.splitlines())
            self._event("robots", f"Read robots.txt for {netloc}.", robots_url)
        except httpx.HTTPError as exc:
            # Unreachable robots.txt is treated as "do not crawl": we'd
            # rather stall than crawl a host whose rules we couldn't read.
            self._event(
                "robots",
                f"Could not read robots.txt for {netloc} ({exc}); skipping host.",
                robots_url,
            )
            self._robots[netloc] = None
            return None
        self._robots[netloc] = parser
        return parser

    def _may_fetch(self, url: str) -> bool:
        parsed = urlparse(url)
        parser = self._robots_for(parsed.netloc, parsed.scheme)
        if parser is None:
            return False
        return parser.can_fetch(USER_AGENT, url)

    def _throttle(self, host: str) -> None:
        delay = self.limits.effective_delay()
        last = self._last_request_at.get(host)
        if last is not None:
            elapsed = time.monotonic() - last
            if elapsed < delay:
                time.sleep(delay - elapsed)
        self._last_request_at[host] = time.monotonic()

    def _host_is_usable(self, host: str) -> bool:
        if host not in self._host_checked:
            ok = _is_public_host(host)
            self._host_checked[host] = ok
            if not ok:
                self._event(
                    "blocked",
                    f"Host {host} does not resolve to a public address — refused.",
                )
        return self._host_checked[host]

    def _admissible(self, url: str) -> bool:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https"):
            return False
        host = normalise_domain(parsed.netloc)
        if not is_host_allowed(host, self.limits.allowed_domains):
            return False
        if not self._host_is_usable(host):
            return False
        return True

    # -- crawl --------------------------------------------------------

    def crawl(self) -> Iterable[FetchedDocument]:
        """Walk the source breadth-first, yielding each document found.

        A generator so the caller can persist and score candidates as
        they arrive — which is what keeps the live progress view moving
        during a long crawl instead of dumping everything at the end.
        """
        started = time.monotonic()
        frontier: deque[tuple[str, int]] = deque([(self.root_url, 0)])
        self._seen_urls.add(urldefrag(self.root_url).url)
        for seed in self.extra_seeds:
            normalised = urldefrag(seed).url
            if normalised in self._seen_urls:
                continue
            self._seen_urls.add(normalised)
            frontier.append((normalised, 0))

        with httpx.Client(
            timeout=_REQUEST_TIMEOUT_SECONDS,
            headers={"User-Agent": USER_AGENT},
            follow_redirects=True,
        ) as client:
            while frontier:
                if self._should_stop():
                    self._event("stopped", "Stop requested — winding down.")
                    return
                if self.stats.pages_visited >= self.limits.max_pages:
                    self._event(
                        "limit",
                        f"Reached the {self.limits.max_pages}-page cap for this "
                        "source; stopping. Raise max pages to go deeper.",
                    )
                    return
                if time.monotonic() - started > _MAX_RUN_SECONDS:
                    self._event(
                        "limit",
                        f"Hit the {_MAX_RUN_SECONDS // 60}-minute run ceiling; "
                        "stopping.",
                    )
                    return

                url, depth = frontier.popleft()
                self.stats.pages_queued = len(frontier)

                if not self._admissible(url):
                    continue
                if not self._may_fetch(url):
                    self._event("robots", "robots.txt disallows this URL.", url)
                    continue

                host = normalise_domain(urlparse(url).netloc)
                self._throttle(host)

                try:
                    document = self._fetch(client, url, depth, frontier)
                except httpx.HTTPError as exc:
                    self._event("error", f"Fetch failed: {exc}", url)
                    continue

                self.stats.pages_visited += 1
                self._on_progress(self.stats)
                if document is not None:
                    yield document

    def _fetch(
        self,
        client: httpx.Client,
        url: str,
        depth: int,
        frontier: deque[tuple[str, int]],
    ) -> FetchedDocument | None:
        """Fetch one URL: enqueue its links, or return it as a document."""
        with client.stream("GET", url) as response:
            content_type = (
                response.headers.get("content-type", "").split(";")[0].strip().lower()
            )
            is_document = _looks_like_document(url, content_type)
            cap = _MAX_DOCUMENT_BYTES if is_document else _MAX_HTML_BYTES

            chunks: list[bytes] = []
            total = 0
            for chunk in response.iter_bytes():
                total += len(chunk)
                if total > cap:
                    self._event(
                        "limit",
                        f"Response exceeded {cap // (1024 * 1024)}MB — abandoned.",
                        url,
                    )
                    return None
                chunks.append(chunk)
            body = b"".join(chunks)

        self.stats.bytes_downloaded += len(body)

        if response.status_code >= 400:
            self._event("error", f"HTTP {response.status_code}.", url)
            return None

        if is_document:
            digest = hashlib.sha256(body).hexdigest()
            if digest in self._seen_hashes:
                self._event("duplicate", "Identical document already seen.", url)
                return None
            self._seen_hashes.add(digest)
            self.stats.documents_found += 1
            self._event("document", f"Found document ({len(body):,} bytes).", url)
            return FetchedDocument(
                url=str(response.url),
                referrer=url if str(response.url) != url else None,
                filename=_filename_for(str(response.url)),
                content=body,
                content_type=content_type or "application/pdf",
                http_status=response.status_code,
                fetched_at=datetime.now(timezone.utc),
            )

        if not any(ct in content_type for ct in _HTML_CONTENT_TYPES):
            return None

        parser = _LinkExtractor()
        try:
            parser.feed(body.decode("utf-8", errors="replace"))
        except Exception:
            # A malformed page shouldn't end the crawl.
            self._event("error", "Could not parse HTML.", url)
            return None

        self.stats.pages_ok += 1
        self._on_page(
            FetchedPage(
                url=str(response.url),
                title=parser.title.strip(),
                text=_visible_text(body),
                links=[urldefrag(urljoin(url, h)).url for h in parser.links],
                http_status=response.status_code,
                fetched_at=datetime.now(timezone.utc),
            )
        )

        if depth >= self.limits.max_depth:
            return None
        self._enqueue_links(parser.links, url, depth, frontier)
        return None

    def _enqueue_links(
        self,
        hrefs: list[str],
        page_url: str,
        depth: int,
        frontier: deque[tuple[str, int]],
    ) -> None:
        added = 0
        for href in hrefs:
            absolute = urldefrag(urljoin(page_url, href)).url
            if absolute in self._seen_urls:
                continue
            if not self._admissible(absolute):
                continue
            self._seen_urls.add(absolute)
            if self._prioritise(absolute):
                frontier.appendleft((absolute, depth + 1))
            else:
                frontier.append((absolute, depth + 1))
            added += 1
        self.stats.pages_queued = len(frontier)
        if added:
            self._event(
                "links", f"Queued {added} new link(s) from this page.", page_url
            )
