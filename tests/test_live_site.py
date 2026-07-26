"""Optional checks against the live site.

Skipped by default and in CI. The rest of the suite runs against committed
fixtures so it cannot break when the site changes -- but that safety has a cost:
if the live markup drifts, the fixture tests keep passing while real crawls
silently degrade.

These tests close that gap. Run them deliberately, not on every commit:

    BOOKSCRAPE_LIVE=1 python -m pytest tests/test_live_site.py -v

They make a small number of real requests at the default polite delay.
"""

from __future__ import annotations

import os

import pytest

from bookscrape.crawler import CrawlConfig, Crawler
from bookscrape.parser import find_next_page, parse_listing

LIVE = os.environ.get("BOOKSCRAPE_LIVE") == "1"
pytestmark = pytest.mark.skipif(
    not LIVE, reason="set BOOKSCRAPE_LIVE=1 to run checks against the live site"
)

START = "https://books.toscrape.com/catalogue/page-1.html"


@pytest.fixture(scope="module")
def live_page() -> str:
    with Crawler(CrawlConfig(delay=1.0)) as crawler:
        return crawler.fetch(START)


class TestLiveMarkupStillMatches:
    def test_cards_are_still_found(self, live_page):
        # If the site renames article.product_pod, this fails while the
        # fixture tests keep passing. That is the point.
        books, stats = parse_listing(live_page, START)
        assert stats.cards_seen == 20
        assert stats.books_parsed == 20
        assert stats.skipped == []

    def test_fields_are_still_populated(self, live_page):
        books, _ = parse_listing(live_page, START)
        assert all(b.title for b in books)
        assert all(b.price is not None for b in books)
        assert all(b.rating is not None for b in books)

    def test_pagination_link_still_present(self, live_page):
        assert find_next_page(live_page, START) is not None


class TestLiveCrawl:
    def test_two_page_crawl_is_clean(self):
        with Crawler(CrawlConfig(delay=1.0, max_pages=2)) as crawler:
            books = list(crawler.crawl_listing(START))
        assert len(books) == 40
        assert crawler.stats.errors == []
        assert crawler.stats.duplicates_dropped == 0
        assert len({b.url for b in books}) == 40

    def test_detail_page_still_parses(self):
        with Crawler(CrawlConfig(delay=1.0, max_pages=1)) as crawler:
            first = next(iter(crawler.crawl_listing(START)))
            enriched = crawler.enrich(first)
        assert enriched.upc
        assert enriched.category
        assert enriched.description
