# bookscrape

[![tests](https://github.com/xuexuennnn/bookscrape/actions/workflows/test.yml/badge.svg?branch=main)](https://github.com/xuexuennnn/bookscrape/actions/workflows/test.yml)


Scrape [books.toscrape.com](https://books.toscrape.com) into structured CSV, JSON, or
JSON Lines.

The problem it solves: a scraper is easy to write and hard to keep working. The quick
version stops at page one because it never followed the pagination link, gets banned
because it hammered the site as fast as the network allowed, returns duplicates because
the same item is linked from several pages, and its tests break every time the site
changes a class name.

This handles those four cases and has tests that prove it.

## Scope and compliance

The target is [books.toscrape.com](https://books.toscrape.com), a sandbox published by
Zyte specifically for scraping practice. It hosts invented book data, requires no
authentication, and exists to be scraped.

Checked on 2026-07-26:

- `https://books.toscrape.com/robots.txt` returns HTTP 404, so no crawl restrictions
  are published
- The site is documented as a scraping sandbox

Defaults are polite: one request at a time, one second between requests plus jitter, an
honest User-Agent that identifies the tool, and no concurrency. Passing `--delay` below
0.5 prints a warning.

**Do not point this at a site that has not invited automated access.** The parsers are
specific to this site's markup, and the politeness defaults are the minimum, not a
target to tune down. Check the target's robots.txt and terms of service first. Nothing
here attempts to evade rate limits, rotate identities, or bypass access controls.

## Install

Requires Python 3.10+.

```sh
git clone https://github.com/xuexuennnn/bookscrape.git
cd bookscrape
python -m venv .venv && .venv/bin/pip install -r requirements.txt
```

No credentials are needed. The site is public.

## Usage

```sh
# First two pages to CSV
python -m bookscrape.cli -o books.csv --max-pages 2

# One page with detail pages, as JSON
python -m bookscrape.cli -o books.json --format json --max-pages 1 --details

# The whole catalogue as JSON Lines (50 pages, ~1000 books, several minutes)
python -m bookscrape.cli -o books.jsonl --format jsonl
```

`--details` fetches each book's product page for UPC, category, description, and review
count. That is one extra request per book, so a full catalogue crawl with details is
roughly 1050 requests. It is opt-in for that reason.

Exit codes: `0` clean, `2` completed with recorded errors (partial data is still
written), `1` write failure, `130` interrupted.

## Real output

```
$ python -m bookscrape.cli -o examples/sample-books.csv --max-pages 1 --details
16:39:02 INFO pages=1 requests=21 retries=0 books=20 duplicates=0 errors=0
wrote 20 books to examples/sample-books.csv
```

```csv
title,price,currency,rating,in_stock,stock_count,category,upc,review_count,url,description
A Light in the Attic,51.77,£,3,True,22,Poetry,a897fe39b1053632,0,https://books.toscrape.com/...
```

The full file is committed at `examples/sample-books.csv`. All 20 rows carry a price,
rating, category, and UPC.

## How it handles the awkward parts

**Pagination** follows the site's own `li.next` link rather than incrementing a `?page=`
counter, so the crawl stops exactly where the site says it ends. Verified against a live
two-page crawl: 40 books, 0 duplicates.

**Rate limiting** is a fixed delay plus jitter between requests, sequential by design.
Jitter avoids a perfectly periodic pattern. Measured on a real run: 21 requests in 18.9
seconds at `--delay 0.6`.

**Retries** distinguish what is worth repeating. 429 and 5xx get exponential backoff.
404 fails immediately, because a missing page stays missing and retrying only wastes the
server's time. Transport errors are retried.

**Deduplication** is by URL. The same book is reachable from several category listings,
so a crawl without this returns repeats. The counter is reported rather than hidden.

**Degraded runs stay useful.** A card that will not parse is skipped and recorded, not
raised, so one broken item does not lose the other nineteen. A failed detail fetch keeps
the listing-level data instead of discarding the book. Both are counted, and the exit
code reflects them.

## Tests

```sh
python -m pip install -r requirements-dev.txt
python -m pytest -q
```

```
68 passed in 0.25s
```

The suite never touches the network. Parser tests run against HTML fixtures captured
from the real site and committed under `tests/fixtures/`, so the site changing or going
down cannot break the build. Crawler tests use `httpx.MockTransport`, which exercises
the real httpx request path while serving canned responses, with the sleeper injected so
retry and rate-limit paths are tested without spending real seconds.

The fixture tests were checked by mutation: reverting the full-title lookup to the
truncated visible text, taking the wrong breadcrumb element for the category, and
dropping the skipped-card counter each produced failures. Tests that cannot fail are not
evidence.

CI runs on Python 3.10 through 3.13. Actions are pinned to commit SHAs, not tags.

## Limitations

- Parsers are specific to books.toscrape.com's markup and will not work elsewhere
  without changes.
- Sequential only. No concurrency, by design.
- No resume. An interrupted crawl restarts from the beginning.
- `--format json` holds all records in memory to emit a valid array. Use `jsonl` or
  `csv` for large crawls.
- No JavaScript rendering. The target site is static HTML; a JS-driven site would need
  a browser engine.
- Fixtures are a snapshot. If the live site changes its markup, the tests keep passing
  while real crawls degrade, so `--max-pages 1` against the live site is the check that
  catches drift.

## License

MIT. See `LICENSE`.

Not affiliated with Zyte or the operators of books.toscrape.com.
