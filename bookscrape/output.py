"""Structured output: CSV and JSON."""

from __future__ import annotations

import csv
import json
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

from .parser import Book

FIELDS = [
    "title",
    "price",
    "currency",
    "rating",
    "in_stock",
    "stock_count",
    "category",
    "upc",
    "review_count",
    "url",
    "description",
]


def _row(book: Book) -> dict[str, Any]:
    data = book.to_dict()
    # Newlines inside a description would split one record across CSV rows.
    data["description"] = " ".join((data.get("description") or "").split())
    return data


def write_csv(books: Iterable[Book], path: Path, *, fields: list[str] | None = None) -> int:
    """Stream books to CSV. Returns the row count.

    Rows are written as they arrive rather than materialised first, so memory
    stays flat on a large crawl.

    utf-8-sig lets Excel open the file without mangling non-ASCII text, and
    newline="" is required by the csv module to avoid blank interleaved rows.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields or FIELDS, extrasaction="ignore")
        writer.writeheader()
        for book in books:
            writer.writerow(_row(book))
            count += 1
    return count


def write_json(books: Iterable[Book], path: Path) -> int:
    """Write books as a JSON array. Returns the record count.

    Unlike the CSV writer this holds the whole list in memory, because a valid
    JSON array cannot be closed correctly otherwise. For very large crawls use
    CSV or JSON Lines.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [_row(book) for book in books]
    with path.open("w", encoding="utf-8") as handle:
        json.dump(rows, handle, indent=2, ensure_ascii=False)
        handle.write("\n")
    return len(rows)


def write_jsonl(books: Iterable[Book], path: Path) -> int:
    """Write one JSON object per line. Streams, and is resumable by line."""
    path.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with path.open("w", encoding="utf-8") as handle:
        for book in books:
            handle.write(json.dumps(_row(book), ensure_ascii=False) + "\n")
            count += 1
    return count


def tee(books: Iterable[Book], sink: list[Book]) -> Iterator[Book]:
    """Pass books through while collecting them, for summary stats."""
    for book in books:
        sink.append(book)
        yield book
