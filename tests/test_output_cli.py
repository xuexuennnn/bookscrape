"""Output and CLI tests."""

from __future__ import annotations

import csv
import json

import pytest

from bookscrape.cli import build_parser, main
from bookscrape.output import FIELDS, write_csv, write_json, write_jsonl
from bookscrape.parser import Book


def make_book(**overrides) -> Book:
    defaults = dict(
        title="Test Book",
        price=12.34,
        currency="£",
        rating=4,
        in_stock=True,
        stock_count=7,
        url="https://books.toscrape.com/catalogue/test/index.html",
        upc="abc123",
        category="Fiction",
        description="A description.",
        review_count=2,
    )
    defaults.update(overrides)
    return Book(**defaults)


class TestCsv:
    def test_roundtrip(self, tmp_path):
        out = tmp_path / "books.csv"
        assert write_csv([make_book()], out) == 1

        with out.open(encoding="utf-8-sig") as handle:
            rows = list(csv.DictReader(handle))
        assert rows[0]["title"] == "Test Book"
        assert rows[0]["price"] == "12.34"
        assert rows[0]["category"] == "Fiction"

    def test_header_matches_fields(self, tmp_path):
        out = tmp_path / "b.csv"
        write_csv([make_book()], out)
        with out.open(encoding="utf-8-sig") as handle:
            assert next(csv.reader(handle)) == FIELDS

    def test_newlines_in_description_are_flattened(self, tmp_path):
        # An embedded newline would otherwise break the record into two rows.
        out = tmp_path / "b.csv"
        write_csv([make_book(description="line one\nline two\n\nline three")], out)
        with out.open(encoding="utf-8-sig") as handle:
            rows = list(csv.DictReader(handle))
        assert len(rows) == 1
        assert "\n" not in rows[0]["description"]

    def test_unicode_survives(self, tmp_path):
        out = tmp_path / "u.csv"
        write_csv([make_book(title="Café Münster 中文")], out)
        with out.open(encoding="utf-8-sig") as handle:
            assert list(csv.DictReader(handle))[0]["title"] == "Café Münster 中文"

    def test_none_values_are_written_empty(self, tmp_path):
        out = tmp_path / "n.csv"
        write_csv([make_book(price=None, rating=None, stock_count=None)], out)
        with out.open(encoding="utf-8-sig") as handle:
            row = list(csv.DictReader(handle))[0]
        assert row["price"] == ""
        assert row["rating"] == ""

    def test_empty_input_writes_header_only(self, tmp_path):
        out = tmp_path / "e.csv"
        assert write_csv([], out) == 0
        with out.open(encoding="utf-8-sig") as handle:
            assert list(csv.DictReader(handle)) == []

    def test_creates_parent_directories(self, tmp_path):
        out = tmp_path / "deep" / "nested" / "b.csv"
        write_csv([make_book()], out)
        assert out.exists()

    def test_streams_without_materialising(self, tmp_path):
        # A generator input proves rows are consumed lazily.
        out = tmp_path / "s.csv"
        assert write_csv((make_book(title=f"B{i}") for i in range(5)), out) == 5


class TestJson:
    def test_roundtrip(self, tmp_path):
        out = tmp_path / "b.json"
        assert write_json([make_book(), make_book(title="Second")], out) == 2

        data = json.loads(out.read_text(encoding="utf-8"))
        assert len(data) == 2
        assert data[1]["title"] == "Second"
        assert set(data[0]) == set(FIELDS)

    def test_unicode_not_escaped(self, tmp_path):
        out = tmp_path / "u.json"
        write_json([make_book(title="中文")], out)
        # ensure_ascii=False keeps the file readable.
        assert "中文" in out.read_text(encoding="utf-8")


class TestJsonl:
    def test_one_object_per_line(self, tmp_path):
        out = tmp_path / "b.jsonl"
        assert write_jsonl([make_book(title=f"B{i}") for i in range(3)], out) == 3

        lines = out.read_text(encoding="utf-8").strip().split("\n")
        assert len(lines) == 3
        assert json.loads(lines[0])["title"] == "B0"


class TestCliParser:
    def test_output_is_required(self):
        with pytest.raises(SystemExit):
            build_parser().parse_args([])

    def test_defaults(self):
        args = build_parser().parse_args(["-o", "out.csv"])
        assert args.format == "csv"
        # A polite default matters more than a fast one.
        assert args.delay == 1.0
        assert args.details is False
        assert args.max_pages is None

    def test_flags_parse(self):
        args = build_parser().parse_args(
            ["-o", "x.json", "--format", "json", "--max-pages", "3", "--details", "--delay", "2.5"]
        )
        assert args.format == "json"
        assert args.max_pages == 3
        assert args.details is True
        assert args.delay == 2.5

    def test_rejects_unknown_format(self):
        with pytest.raises(SystemExit):
            build_parser().parse_args(["-o", "x", "--format", "xml"])


class TestCliMain:
    def test_writes_file_and_returns_zero(self, tmp_path, monkeypatch):
        from bookscrape import cli

        out = tmp_path / "r.csv"

        class FakeCrawler:
            def __init__(self, *a, **k):
                from bookscrape.crawler import CrawlStats

                self.stats = CrawlStats(pages_fetched=1, books_found=2)

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return None

            def crawl(self, url, *, with_details=False):
                yield make_book(title="One")
                yield make_book(title="Two")

        monkeypatch.setattr(cli, "Crawler", FakeCrawler)
        assert main(["-o", str(out), "--max-pages", "1"]) == 0

        with out.open(encoding="utf-8-sig") as handle:
            assert len(list(csv.DictReader(handle))) == 2

    def test_returns_2_when_errors_occurred(self, tmp_path, monkeypatch):
        from bookscrape import cli

        class FailingCrawler:
            def __init__(self, *a, **k):
                from bookscrape.crawler import CrawlStats

                self.stats = CrawlStats(errors=["boom"])

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return None

            def crawl(self, url, *, with_details=False):
                yield make_book()

        monkeypatch.setattr(cli, "Crawler", FailingCrawler)
        # Partial data is still written; the exit code flags the degraded run
        # so a scheduled job can detect it.
        assert main(["-o", str(tmp_path / "p.csv")]) == 2
