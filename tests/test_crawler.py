"""Crawler tests.

Uses httpx.MockTransport, which runs the real httpx request path (headers, URL
resolution, redirects) while serving canned responses. A hand-rolled fake client
would hide integration mistakes.

The sleeper is injected everywhere, so retry and rate-limit paths are tested
without spending real seconds.
"""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from bookscrape.crawler import CrawlConfig, CrawlError, Crawler

FIXTURES = Path(__file__).parent / "fixtures"
BASE = "https://books.toscrape.com/catalogue/page-1.html"


@pytest.fixture(scope="module")
def listing_html() -> str:
    return (FIXTURES / "listing.html").read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def detail_html() -> str:
    return (FIXTURES / "detail.html").read_text(encoding="utf-8")


def make_crawler(handler, **config_kwargs):
    """Crawler backed by MockTransport, recording sleeps instead of sleeping."""
    slept: list[float] = []
    client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)
    crawler = Crawler(CrawlConfig(**config_kwargs), client=client, sleeper=slept.append)
    return crawler, slept


class TestFetchRetries:
    def test_retries_500_then_succeeds(self):
        calls = {"n": 0}

        def handler(request):
            calls["n"] += 1
            if calls["n"] < 3:
                return httpx.Response(500)
            return httpx.Response(200, text="ok")

        crawler, slept = make_crawler(handler)
        assert crawler.fetch(BASE) == "ok"
        assert calls["n"] == 3
        assert crawler.stats.retries == 2
        # Exponential: 2^1 then 2^2.
        assert slept == [2.0, 4.0]

    def test_retries_429(self):
        calls = {"n": 0}

        def handler(request):
            calls["n"] += 1
            return httpx.Response(429) if calls["n"] == 1 else httpx.Response(200, text="ok")

        crawler, _ = make_crawler(handler)
        assert crawler.fetch(BASE) == "ok"
        assert crawler.stats.retries == 1

    def test_404_fails_immediately(self):
        calls = {"n": 0}

        def handler(request):
            calls["n"] += 1
            return httpx.Response(404)

        crawler, _ = make_crawler(handler)
        with pytest.raises(CrawlError, match="404"):
            crawler.fetch(BASE)
        # A missing page stays missing; retrying only wastes the server's time.
        assert calls["n"] == 1

    def test_gives_up_after_max_retries(self):
        def handler(request):
            return httpx.Response(503)

        crawler, _ = make_crawler(handler, max_retries=3)
        with pytest.raises(CrawlError, match="failed after 3 attempts"):
            crawler.fetch(BASE)
        assert crawler.stats.requests_made == 3

    def test_transport_error_is_retried(self):
        calls = {"n": 0}

        def handler(request):
            calls["n"] += 1
            if calls["n"] == 1:
                raise httpx.ConnectError("refused")
            return httpx.Response(200, text="ok")

        crawler, _ = make_crawler(handler)
        assert crawler.fetch(BASE) == "ok"

    def test_sends_user_agent(self):
        seen = {}

        def handler(request):
            seen["ua"] = request.headers.get("user-agent")
            return httpx.Response(200, text="ok")

        # An honest UA is part of scraping politely.
        crawler = Crawler(
            CrawlConfig(),
            client=httpx.Client(
                transport=httpx.MockTransport(handler),
                headers={"User-Agent": CrawlConfig().user_agent},
            ),
            sleeper=lambda _: None,
        )
        crawler.fetch(BASE)
        assert "bookscrape" in seen["ua"]


class TestRateLimiting:
    def test_sleeps_between_pages(self, listing_html):
        pages = {
            "page-1.html": listing_html,
            "page-2.html": "<html><body>end</body></html>",
        }

        def handler(request):
            name = request.url.path.split("/")[-1]
            return httpx.Response(200, text=pages.get(name, ""))

        crawler, slept = make_crawler(handler, delay=1.0, jitter=0.0)
        list(crawler.crawl_listing(BASE))
        # One inter-page delay: after page 1, before page 2.
        assert slept == [1.0]

    def test_jitter_stays_within_bounds(self):
        config = CrawlConfig(delay=1.0, jitter=0.5)
        for _ in range(50):
            assert 1.0 <= config.wait() <= 1.5


class TestPagination:
    def test_follows_next_until_exhausted(self, listing_html):
        served = []

        def handler(request):
            name = request.url.path.split("/")[-1]
            served.append(name)
            if name == "page-1.html":
                return httpx.Response(200, text=listing_html)
            return httpx.Response(200, text="<html><body>no pager</body></html>")

        crawler, _ = make_crawler(handler, jitter=0.0)
        books = list(crawler.crawl_listing(BASE))
        assert served == ["page-1.html", "page-2.html"]
        assert len(books) == 20
        assert crawler.stats.pages_fetched == 2

    def test_max_pages_caps_the_crawl(self, listing_html):
        def handler(request):
            # Always advertises a next page; only max_pages stops this.
            return httpx.Response(200, text=listing_html)

        crawler, _ = make_crawler(handler, max_pages=3, jitter=0.0)
        list(crawler.crawl_listing(BASE))
        assert crawler.stats.pages_fetched == 3

    def test_error_mid_crawl_stops_and_records(self, listing_html):
        def handler(request):
            name = request.url.path.split("/")[-1]
            if name == "page-1.html":
                return httpx.Response(200, text=listing_html)
            return httpx.Response(404)

        crawler, _ = make_crawler(handler, jitter=0.0)
        books = list(crawler.crawl_listing(BASE))
        # Page 1 data is kept; the failure is recorded rather than raised.
        assert len(books) == 20
        assert len(crawler.stats.errors) == 1


class TestDeduplication:
    def test_repeated_urls_are_dropped(self, listing_html):
        calls = {"n": 0}

        def handler(request):
            calls["n"] += 1
            # Serve the same 20 books twice, then stop.
            if calls["n"] <= 2:
                return httpx.Response(200, text=listing_html)
            return httpx.Response(200, text="<html><body>end</body></html>")

        crawler, _ = make_crawler(handler, max_pages=2, jitter=0.0)
        books = list(crawler.crawl_listing(BASE))
        assert len(books) == 20
        assert crawler.stats.duplicates_dropped == 20
        assert len({b.url for b in books}) == 20


class TestDetailEnrichment:
    def test_with_details_fetches_each_book(self, listing_html, detail_html):
        def handler(request):
            name = request.url.path.split("/")[-1]
            if name == "page-1.html":
                return httpx.Response(200, text=listing_html)
            if name == "page-2.html":
                return httpx.Response(200, text="<html><body>end</body></html>")
            return httpx.Response(200, text=detail_html)

        crawler, _ = make_crawler(handler, max_pages=1, jitter=0.0)
        books = list(crawler.crawl(BASE, with_details=True))
        assert len(books) == 20
        # Detail-only fields are now populated.
        assert all(b.upc for b in books)
        assert all(b.category for b in books)

    def test_detail_failure_keeps_listing_data(self, listing_html):
        def handler(request):
            name = request.url.path.split("/")[-1]
            if name == "page-1.html":
                return httpx.Response(200, text=listing_html)
            if name == "page-2.html":
                return httpx.Response(200, text="<html><body>end</body></html>")
            return httpx.Response(404)

        crawler, _ = make_crawler(handler, max_pages=1, jitter=0.0)
        books = list(crawler.crawl(BASE, with_details=True))
        # Degraded, not lost: titles survive even though enrichment failed.
        assert len(books) == 20
        assert all(b.title for b in books)
        assert len(crawler.stats.errors) == 20


class TestStats:
    def test_summary_reports_counters(self, listing_html):
        def handler(request):
            name = request.url.path.split("/")[-1]
            if name == "page-1.html":
                return httpx.Response(200, text=listing_html)
            return httpx.Response(200, text="<html><body>end</body></html>")

        crawler, _ = make_crawler(handler, jitter=0.0)
        list(crawler.crawl_listing(BASE))
        summary = crawler.stats.summary()
        assert "books=20" in summary
        assert "pages=2" in summary
