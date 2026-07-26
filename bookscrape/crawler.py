"""Crawler: rate limiting, retries, and deduplication.

Network concerns live here and parsing lives in ``parser``. That split is what
lets the parser suite run against fixtures with no network at all.

Politeness is not optional in a scraper. A fixed delay between requests, a
single connection, and an honest User-Agent keep the load on a public site
close to that of a human reader. Concurrency is deliberately absent.
"""

from __future__ import annotations

import logging
import random
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any, Callable

import httpx

from .parser import Book, ParseStats, find_next_page, parse_detail, parse_listing

log = logging.getLogger("bookscrape")

DEFAULT_UA = "bookscrape/0.1 (+https://github.com/xuexuennnn/bookscrape)"


@dataclass
class CrawlConfig:
    """Crawl limits. Defaults are conservative on purpose."""

    delay: float = 1.0
    jitter: float = 0.3
    max_retries: int = 3
    backoff_base: float = 2.0
    timeout: float = 20.0
    max_pages: int | None = None
    user_agent: str = DEFAULT_UA

    def wait(self) -> float:
        """Delay before the next request, with jitter.

        Jitter avoids a perfectly periodic request pattern, which is both
        unfriendly to the server and trivially identifiable.
        """
        return self.delay + random.uniform(0, self.jitter)


@dataclass
class CrawlStats:
    """Outcome counters, so a caller can distinguish a clean run from a partial one."""

    pages_fetched: int = 0
    requests_made: int = 0
    retries: int = 0
    books_found: int = 0
    duplicates_dropped: int = 0
    errors: list[str] = field(default_factory=list)
    parse_skipped: list[str] = field(default_factory=list)

    def summary(self) -> str:
        return (
            f"pages={self.pages_fetched} requests={self.requests_made} "
            f"retries={self.retries} books={self.books_found} "
            f"duplicates={self.duplicates_dropped} errors={len(self.errors)}"
        )


class CrawlError(RuntimeError):
    """A request failed after exhausting retries."""


class Crawler:
    """Sequential, rate-limited crawler."""

    def __init__(
        self,
        config: CrawlConfig | None = None,
        *,
        client: httpx.Client | None = None,
        sleeper: Callable[[float], Any] = time.sleep,
    ) -> None:
        self.config = config or CrawlConfig()
        self.stats = CrawlStats()
        self.sleeper = sleeper
        self._owns_client = client is None
        self._client = client or httpx.Client(
            headers={"User-Agent": self.config.user_agent},
            timeout=self.config.timeout,
            follow_redirects=True,
        )
        # Deduplication key is the URL. The site links the same book from
        # several category pages, so a crawl without this returns repeats.
        self._seen: set[str] = set()

    def __enter__(self) -> Crawler:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def fetch(self, url: str) -> str:
        """GET a URL with retries. Raises CrawlError when retries run out."""
        last_error = ""
        for attempt in range(self.config.max_retries):
            if attempt > 0:
                delay = self.config.backoff_base**attempt
                log.warning("retry %d/%d for %s in %.1fs", attempt, self.config.max_retries - 1, url, delay)
                self.sleeper(delay)
                self.stats.retries += 1

            try:
                self.stats.requests_made += 1
                response = self._client.get(url)
            except httpx.TransportError as exc:
                last_error = f"transport error: {exc}"
                continue

            if response.status_code == 200:
                return response.text

            # 404 means the page is genuinely absent; retrying cannot fix it.
            if response.status_code == 404:
                raise CrawlError(f"404 not found: {url}")

            # 429 and 5xx are worth another attempt.
            if response.status_code == 429 or response.status_code >= 500:
                last_error = f"HTTP {response.status_code}"
                continue

            raise CrawlError(f"HTTP {response.status_code} for {url}")

        raise CrawlError(f"failed after {self.config.max_retries} attempts: {url} ({last_error})")

    def crawl_listing(self, start_url: str) -> Iterator[Book]:
        """Walk catalogue pages from ``start_url``, yielding unique books.

        A generator so a large crawl can be written out incrementally instead of
        being held in memory.
        """
        url: str | None = start_url
        pages = 0

        while url:
            log.info("fetching page %d: %s", pages + 1, url)
            try:
                html = self.fetch(url)
            except CrawlError as exc:
                # Stop rather than skip: a gap mid-pagination means the rest of
                # the walk is unreliable.
                self.stats.errors.append(str(exc))
                log.error("stopping crawl: %s", exc)
                return

            self.stats.pages_fetched += 1
            books, parse_stats = parse_listing(html, url)
            self.stats.parse_skipped.extend(parse_stats.skipped)

            for book in books:
                if book.url in self._seen:
                    self.stats.duplicates_dropped += 1
                    continue
                self._seen.add(book.url)
                self.stats.books_found += 1
                yield book

            pages += 1
            if self.config.max_pages is not None and pages >= self.config.max_pages:
                log.info("stopping at max_pages=%d", self.config.max_pages)
                return

            url = find_next_page(html, url)
            if url:
                self.sleeper(self.config.wait())

    def enrich(self, book: Book) -> Book:
        """Fetch a book's detail page for UPC, category, and description.

        On failure the original book is returned rather than raising, so one bad
        detail page does not discard an otherwise complete listing row.
        """
        try:
            html = self.fetch(book.url)
        except CrawlError as exc:
            self.stats.errors.append(f"detail failed for {book.url}: {exc}")
            log.warning("detail fetch failed, keeping listing data: %s", book.url)
            return book
        return parse_detail(html, book.url)

    def crawl(self, start_url: str, *, with_details: bool = False) -> Iterator[Book]:
        """Crawl listings, optionally following each book's detail page.

        ``with_details`` costs one extra request per book. On a 1000-book crawl
        at the default one-second delay that is roughly seventeen extra minutes,
        which is why it is opt-in.
        """
        for book in self.crawl_listing(start_url):
            if with_details:
                self.sleeper(self.config.wait())
                yield self.enrich(book)
            else:
                yield book
