"""Shared constants and helpers used across ATS adapters."""

import time
from http import cookiejar
from urllib.parse import urlparse

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from adapters.record import is_blank

TIMEOUT = (5, 20)  # (connect, read) — split so reads stay generous

# status=0: Workday's own 429 backoff stays the sole throttle owner.
# allowed_methods=None: every POST here is idempotent (search/paging).
_RETRY = Retry(total=2, connect=2, read=2, status=0, other=0,
               allowed_methods=None, backoff_factor=0.5, raise_on_status=False)


def new_session():
    """Session with retry policy mounted; use when the board needs its own cookie jar."""
    sess = requests.Session()
    # Default caches pools for 10 hosts; the shared session talks to hundreds.
    adapter = HTTPAdapter(max_retries=_RETRY, pool_connections=128, pool_maxsize=32)
    sess.mount("https://", adapter)
    sess.mount("http://", adapter)
    return sess


class _BlockCookies(cookiejar.DefaultCookiePolicy):

    def set_ok(self, cookie, request):
        return False


# Cookies blocked so boards can't leak state between companies — stateless, thread-safe.
HTTP = new_session()
HTTP.cookies.set_policy(_BlockCookies())

DELAY_SCALE = 0.2  # multiplier for inter-page pauses; set from config

HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) jobwatch/1.0",  # Workday is picky
    "Accept": "application/json",
    "Content-Type": "application/json",
}

BROWSER_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)


def polite_sleep(seconds):
    """Sleep `seconds` scaled by DELAY_SCALE."""
    if DELAY_SCALE > 0:
        time.sleep(seconds * DELAY_SCALE)


def fill_blank_locations(board, jobs, lookup):
    """Last-resort location fallback, in place: each job whose location is blank
    and whose title the advisory `board["title_ok"]` says could pass the filters
    gets `lookup(job)`. That is one request per job, so a pause follows each.
    Jobs that already have a location are left untouched. `lookup` returns ""
    rather than raising when its source fails, so the fallback can't sink a board."""
    title_ok = board.get("title_ok") or (lambda _t: True)
    for job in jobs:
        if is_blank(job["location"]) and title_ok(job["title"]):
            job["location"] = lookup(job)
            polite_sleep(0.5)


def declared_total(value, received, page_size):
    """The total to page up to: `value`, as the site declared it. Without one, a page that
    isn't full is the whole board. A full page could be followed by more, which would be
    lost without a word, so that fails the board. `received` is how many rows the page
    had as sent, before drop_nulls takes the empty ones out."""
    if not is_blank(value):
        return value
    if received >= page_size:
        raise ValueError("a full page of postings but no total: can't tell if there are more")
    return received


def latest_total(previous, value, received):
    """The latest total a site declared, given the one before (`previous`) and this
    page's `value` and row count. A page without a total keeps the one before, and so
    does a page without rows: one past the end can declare 0. The first total stands
    even on an empty page, so a board that declares postings but returns none fails."""
    if is_blank(value) or (not received and previous is not None):
        return previous
    return value


def distinct_postings(rows, key):
    """How many postings `rows` holds, as the site identifies them: by `row[key]`. A
    row read twice (postings shift between pages) counts once; a row without one
    counts alone."""
    ids = [str(r[key]) for r in rows if not is_blank(r.get(key))]
    return len(set(ids)) + len(rows) - len(ids)


def report_read(board, *, read, total, estimate=False, unreadable=0, limit=False,
                stopped_at=None, pages=None):
    """Tell the board fetch function how much of the board was read; nothing happens when
    the adapter is called without one. A paged adapter calls this once it has stopped:

      - `read`: distinct postings received, counted as the site identifies them, before
        the adapter filters any out. Unreadable rows count here too.
      - `total`: the latest total the site declared, or None when it declared none.
      - `estimate`: whether that total is the site's estimate rather than a count.
      - `unreadable`: rows received that the adapter couldn't read.
      - `limit`: a fixed page limit stopped the read while more pages remained (as
        Workday's 2,000-posting cap does).
      - `stopped_at`: the page that came back with no new postings before the end the
        site declared (a page count, or a flag saying more remain), or None when paging
        reached that end. It shows a read stopped short even when the site declares
        no total to compare against.
      - `pages`: the page count the site declared, when `stopped_at` is set and it
        declared one.

    A search run more than once (one per keyword) reports each run; the reports add up."""
    report = board.get("report_read")
    if report:
        report(read=read, total=total, estimate=estimate, unreadable=unreadable, limit=limit,
               stopped_at=stopped_at, pages=pages)


def _slug_from_url(url, fallback_field, board):
    """Last non-empty path segment, or board[fallback_field] if set."""
    if board.get(fallback_field):
        return board[fallback_field]
    segs = [s for s in urlparse(url).path.split("/") if s]
    return segs[-1] if segs else None


def name_from_slug(slug):
    """Display name from a URL slug: 'acme-co' -> 'Acme Co'."""
    return slug.replace("-", " ").replace("_", " ").title()


def pin_slug(field, slug, on_ats):
    """probe_entry for slug-keyed boards (Greenhouse/Lever/Ashby). On the ATS host
    the URL already carries the slug; a white-labelled page pins it in `field`."""
    if not slug:
        return {}
    return {"name": name_from_slug(slug)} if on_ats else {field: slug}
