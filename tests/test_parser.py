"""Parser tests.

Two layers:

1. Unit tests on the small pure helpers, including inputs the live site does
   not currently produce (missing price, malformed rating, absent stock count).
2. Tests against committed HTML fixtures captured from the real site.

The fixtures are what keep this suite honest without making it fragile: the
parsers are exercised against real markup, but the tests do not touch the
network, so they cannot fail because the site changed or went down.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from bookscrape.parser import (
    Book,
    find_next_page,
    parse_availability,
    parse_detail,
    parse_listing,
    parse_price,
    parse_rating,
)

FIXTURES = Path(__file__).parent / "fixtures"
BASE = "https://books.toscrape.com/catalogue/page-1.html"


@pytest.fixture(scope="module")
def listing_html() -> str:
    return (FIXTURES / "listing.html").read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def detail_html() -> str:
    return (FIXTURES / "detail.html").read_text(encoding="utf-8")


class TestParsePrice:
    def test_extracts_amount_and_currency(self):
        assert parse_price("£51.77") == (51.77, "£")

    def test_integer_price(self):
        amount, _ = parse_price("£20")
        assert amount == 20.0

    def test_strips_mojibake_prefix(self):
        # utf-8 read as latin-1 turns £ into Â£; the amount must still parse.
        amount, currency = parse_price("Â£51.77")
        assert amount == 51.77
        assert "Â" not in currency

    @pytest.mark.parametrize("value", ["", "   ", "free", "N/A", None])
    def test_unparseable_returns_none_not_raise(self, value):
        # One bad price must not abort a long crawl.
        amount, _ = parse_price(value or "")
        assert amount is None


class TestParseRating:
    @pytest.mark.parametrize(
        "attr,expected",
        [
            ("star-rating One", 1),
            ("star-rating Three", 3),
            ("star-rating Five", 5),
        ],
    )
    def test_reads_word_from_class(self, attr, expected):
        assert parse_rating(attr) == expected

    def test_order_independent(self):
        assert parse_rating("Four star-rating") == 4

    @pytest.mark.parametrize("attr", [None, "", "star-rating", "star-rating Six"])
    def test_missing_or_unknown_is_none(self, attr):
        assert parse_rating(attr) is None


class TestParseAvailability:
    def test_detail_form_with_count(self):
        assert parse_availability("In stock (22 available)") == (True, 22)

    def test_listing_form_without_count(self):
        # The listing page omits the number; that is normal, not an error.
        assert parse_availability("In stock") == (True, None)

    def test_collapses_whitespace(self):
        assert parse_availability("\n    In stock (7 available)\n  ") == (True, 7)

    def test_out_of_stock(self):
        assert parse_availability("Out of stock") == (False, None)

    def test_empty(self):
        assert parse_availability("") == (False, None)


class TestParseListingFixture:
    def test_parses_every_card_on_the_page(self, listing_html):
        books, stats = parse_listing(listing_html, BASE)
        # The site paginates at 20 per page.
        assert stats.cards_seen == 20
        assert stats.books_parsed == 20
        assert stats.skipped == []
        assert len(books) == 20

    def test_first_book_fields(self, listing_html):
        books, _ = parse_listing(listing_html, BASE)
        first = books[0]
        assert first.title == "A Light in the Attic"
        assert first.price == 51.77
        assert first.rating == 3
        assert first.in_stock is True

    def test_urls_are_absolute(self, listing_html):
        books, _ = parse_listing(listing_html, BASE)
        assert all(b.url.startswith("https://books.toscrape.com/") for b in books)

    def test_full_title_not_truncated(self, listing_html):
        # Visible link text is cut with an ellipsis; the title attribute is not.
        books, _ = parse_listing(listing_html, BASE)
        assert not any(b.title.endswith("...") for b in books)

    def test_every_book_has_a_price(self, listing_html):
        books, _ = parse_listing(listing_html, BASE)
        assert all(isinstance(b.price, float) for b in books)


class TestParseListingEdgeCases:
    def test_empty_html_yields_nothing(self):
        books, stats = parse_listing("", BASE)
        assert books == []
        assert stats.cards_seen == 0

    def test_card_without_link_is_skipped_not_fatal(self):
        html = """
        <article class="product_pod"><p class="price_color">£1.00</p></article>
        <article class="product_pod">
          <h3><a href="x.html" title="Good Book">Good Book</a></h3>
          <p class="price_color">£2.00</p>
        </article>
        """
        books, stats = parse_listing(html, BASE)
        # The broken card is recorded; the valid one still comes through.
        assert stats.cards_seen == 2
        assert len(books) == 1
        assert books[0].title == "Good Book"
        assert len(stats.skipped) == 1

    def test_card_missing_price_still_yields_a_book(self):
        html = '<article class="product_pod"><h3><a href="a.html" title="T">T</a></h3></article>'
        books, _ = parse_listing(html, BASE)
        assert len(books) == 1
        assert books[0].price is None


class TestParseDetailFixture:
    def test_extracts_table_and_breadcrumb(self, detail_html):
        book = parse_detail(detail_html, "https://books.toscrape.com/x/index.html")
        assert book.title == "A Light in the Attic"
        assert book.upc == "a897fe39b1053632"
        assert book.category == "Poetry"
        assert book.price == 51.77
        assert book.stock_count == 22
        assert book.in_stock is True
        assert book.review_count == 0

    def test_description_present_and_clean(self, detail_html):
        book = parse_detail(detail_html, "https://books.toscrape.com/x/index.html")
        assert len(book.description) > 50
        assert "..." not in book.description[:40]

    def test_detail_has_fields_listing_lacks(self, detail_html, listing_html):
        detail = parse_detail(detail_html, "https://books.toscrape.com/x/index.html")
        listing = parse_listing(listing_html, BASE)[0][0]
        # Justifies the extra request per book in --detail mode.
        assert detail.upc and not listing.upc
        assert detail.category and not listing.category

    def test_missing_description_does_not_raise(self):
        html = """
        <div class="product_main"><h1>No Description</h1></div>
        <table class="table-striped"><tr><th>UPC</th><td>abc</td></tr></table>
        """
        book = parse_detail(html, "https://example.com/x")
        assert book.title == "No Description"
        assert book.description == ""


class TestFindNextPage:
    def test_resolves_next_link(self, listing_html):
        nxt = find_next_page(listing_html, BASE)
        assert nxt == "https://books.toscrape.com/catalogue/page-2.html"

    def test_returns_none_on_last_page(self):
        assert find_next_page("<html><body>no pager</body></html>", BASE) is None


class TestBookDataclass:
    def test_to_dict_is_flat_for_csv(self):
        book = Book(
            title="T",
            price=1.0,
            currency="£",
            rating=5,
            in_stock=True,
            stock_count=3,
            url="https://example.com",
        )
        row = book.to_dict()
        assert all(not isinstance(v, (dict, list)) for v in row.values())
        assert row["title"] == "T"
