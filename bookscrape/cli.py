"""Command-line interface."""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from .crawler import CrawlConfig, Crawler
from .output import write_csv, write_json, write_jsonl

CATALOGUE_START = "https://books.toscrape.com/catalogue/page-1.html"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bookscrape",
        description="Scrape books.toscrape.com into CSV, JSON, or JSON Lines.",
        epilog=(
            "books.toscrape.com is a sandbox published for scraping practice. "
            "Do not point this at a site that has not invited automated access."
        ),
    )
    parser.add_argument(
        "-o", "--output", type=Path, required=True, help="output file path"
    )
    parser.add_argument(
        "--format", choices=["csv", "json", "jsonl"], default="csv", help="output format"
    )
    parser.add_argument(
        "--start-url", default=CATALOGUE_START, help="first catalogue page"
    )
    parser.add_argument(
        "--max-pages", type=int, default=None, help="stop after N pages (default: all)"
    )
    parser.add_argument(
        "--details",
        action="store_true",
        help="fetch each book's detail page for UPC, category, description "
        "(one extra request per book)",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=1.0,
        help="seconds between requests (default: 1.0). Lower it only if you own the site.",
    )
    parser.add_argument("--jitter", type=float, default=0.3, help="random extra delay, 0..N seconds")
    parser.add_argument("--max-retries", type=int, default=3, help="attempts per URL")
    parser.add_argument("--timeout", type=float, default=20.0, help="per-request timeout")
    parser.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    parser.add_argument("-q", "--quiet", action="store_true", help="errors only")
    return parser


def configure_logging(*, verbose: bool, quiet: bool) -> None:
    level = logging.DEBUG if verbose else logging.ERROR if quiet else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%H:%M:%S",
        # Logs go to stderr so stdout stays usable in a pipeline.
        stream=sys.stderr,
    )


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    configure_logging(verbose=args.verbose, quiet=args.quiet)
    log = logging.getLogger("bookscrape")

    if args.delay < 0.5:
        log.warning(
            "delay=%.2fs is aggressive for a public site; 1.0s or more is polite",
            args.delay,
        )

    config = CrawlConfig(
        delay=args.delay,
        jitter=args.jitter,
        max_retries=args.max_retries,
        timeout=args.timeout,
        max_pages=args.max_pages,
    )

    writers = {"csv": write_csv, "json": write_json, "jsonl": write_jsonl}

    try:
        with Crawler(config) as crawler:
            books = crawler.crawl(args.start_url, with_details=args.details)
            count = writers[args.format](books, args.output)
            stats = crawler.stats
    except KeyboardInterrupt:
        log.error("interrupted")
        return 130
    except OSError as exc:
        log.error("cannot write %s: %s", args.output, exc)
        return 1

    log.info("%s", stats.summary())
    print(f"wrote {count} books to {args.output}")

    if stats.parse_skipped:
        log.warning("%d cards could not be parsed", len(stats.parse_skipped))
    if stats.errors:
        log.warning("%d request errors occurred", len(stats.errors))
        # Partial data is still written, but the exit code reflects that the
        # run was not clean, so a scheduled job can detect it.
        return 2

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
