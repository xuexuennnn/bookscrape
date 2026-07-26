"""HTML parsing for books.toscrape.com.

Kept free of network code on purpose. Every function here takes HTML text and
returns data, so the whole parsing layer is testable against committed fixtures
without touching the network. That is what stops the unit suite from breaking
when the live site changes or goes down.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from urllib.parse import urljoin

from selectolax.parser import HTMLParser

# The site encodes the star rating as a CSS class, not as text or a number.
RATING_WORDS = {"One": 1, "Two": 2, "Three": 3, "Four": 4, "Five": 5}

# "In stock (22 available)" -> 22
_STOCK_RE = re.compile(r"\((\d+)\s+available\)")

# Prices carry a currency symbol and occasionally a stray leading byte from the
# source encoding, so digits are extracted rather than str.strip("£").
_PRICE_RE = re.compile(r"(\d+(?:\.\d+)?)")


@dataclass(frozen=True)
class Book:
    """One book. Flat by design so it maps to a CSV row without transformation."""

    title: str
    price: float | None
    currency: str
    rating: int | None
    in_stock: bool
    stock_count: int | None
    url: str
    upc: str = ""
    category: str = ""
    description: str = ""
    review_count: int | None = None

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class ParseStats:
    """Counters so a caller can tell a clean run from a silently degraded one."""

    cards_seen: int = 0
    books_parsed: int = 0
    skipped: list[str] = field(default_factory=list)


def parse_price(text: str) -> tuple[float | None, str]:
    """Split a price string into an amount and a currency symbol.

    Returns (None, "") when no digits are present rather than raising, because
    one malformed price should not abort a 1000-item crawl.
    """
    if not text:
        return None, ""
    match = _PRICE_RE.search(text)
    if not match:
        return None, ""
    currency = ""
    for char in text:
        if char.isdigit():
            break
        if not char.isspace() and char.isprintable() and char not in "Â":
            currency += char
    return float(match.group(1)), currency.strip()


def parse_rating(class_attr: str | None) -> int | None:
    """Read the rating out of a ``star-rating Three`` style class attribute."""
    if not class_attr:
        return None
    for token in class_attr.split():
        if token in RATING_WORDS:
            return RATING_WORDS[token]
    return None


def parse_availability(text: str) -> tuple[bool, int | None]:
    """Return (in_stock, count).

    The listing page says only "In stock"; the detail page adds "(22 available)".
    A missing count is therefore normal and is not treated as an error.
    """
    if not text:
        return False, None
    normalised = " ".join(text.split())
    in_stock = "in stock" in normalised.lower()
    match = _STOCK_RE.search(normalised)
    return in_stock, int(match.group(1)) if match else None


def parse_listing(html: str, base_url: str) -> tuple[list[Book], ParseStats]:
    """Parse a catalogue page into books.

    Cards that fail to yield a title or URL are skipped and recorded rather than
    raising, so one broken card does not lose the other nineteen.
    """
    tree = HTMLParser(html)
    stats = ParseStats()
    books: list[Book] = []

    for card in tree.css("article.product_pod"):
        stats.cards_seen += 1

        link = card.css_first("h3 a")
        if link is None:
            stats.skipped.append("card without link")
            continue

        # The visible text is truncated with an ellipsis; the title attribute
        # holds the full string.
        title = link.attributes.get("title") or link.text(strip=True)
        href = link.attributes.get("href")
        if not title or not href:
            stats.skipped.append(f"incomplete card: {title or href or 'unknown'}")
            continue

        price_node = card.css_first("p.price_color")
        price, currency = parse_price(price_node.text(strip=True) if price_node else "")

        rating_node = card.css_first("p.star-rating")
        rating = parse_rating(rating_node.attributes.get("class") if rating_node else None)

        stock_node = card.css_first("p.instock.availability")
        in_stock, stock_count = parse_availability(
            stock_node.text(strip=True) if stock_node else ""
        )

        books.append(
            Book(
                title=title,
                price=price,
                currency=currency,
                rating=rating,
                in_stock=in_stock,
                stock_count=stock_count,
                url=urljoin(base_url, href),
            )
        )
        stats.books_parsed += 1

    return books, stats


def parse_detail(html: str, url: str) -> Book:
    """Parse a product page, which carries UPC, category, and description."""
    tree = HTMLParser(html)

    title_node = tree.css_first("div.product_main h1")
    title = title_node.text(strip=True) if title_node else ""

    price_node = tree.css_first("div.product_main p.price_color")
    price, currency = parse_price(price_node.text(strip=True) if price_node else "")

    rating_node = tree.css_first("div.product_main p.star-rating")
    rating = parse_rating(rating_node.attributes.get("class") if rating_node else None)

    # Breadcrumb is Home > Books > Category > Title, so the category is second
    # from the end.
    crumbs = [li.text(strip=True) for li in tree.css("ul.breadcrumb li")]
    category = crumbs[-2] if len(crumbs) >= 2 else ""

    table: dict[str, str] = {}
    for row in tree.css("table.table-striped tr"):
        key, value = row.css_first("th"), row.css_first("td")
        if key is not None and value is not None:
            table[key.text(strip=True)] = value.text(strip=True)

    in_stock, stock_count = parse_availability(table.get("Availability", ""))

    review_count = None
    if (raw := table.get("Number of reviews", "")).isdigit():
        review_count = int(raw)

    # The description sits in a sibling of #product_description, which is absent
    # on books that have none.
    description = ""
    if (header := tree.css_first("#product_description")) is not None:
        sibling = header.next
        while sibling is not None and sibling.tag != "p":
            sibling = sibling.next
        if sibling is not None:
            description = sibling.text(strip=True)

    return Book(
        title=title,
        price=price,
        currency=currency,
        rating=rating,
        in_stock=in_stock,
        stock_count=stock_count,
        url=url,
        upc=table.get("UPC", ""),
        category=category,
        description=description,
        review_count=review_count,
    )


def find_next_page(html: str, current_url: str) -> str | None:
    """Resolve the ``next`` pagination link, or None on the last page.

    Following the site's own link rather than incrementing a counter means the
    crawl stops exactly when the site says it should.
    """
    tree = HTMLParser(html)
    link = tree.css_first("li.next a")
    if link is None:
        return None
    href = link.attributes.get("href")
    return urljoin(current_url, href) if href else None
