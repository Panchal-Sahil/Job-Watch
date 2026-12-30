"""Shared constants and helpers used across ATS adapters."""

import json
import re
import time
from html import escape
from html.parser import HTMLParser
from http import cookiejar
from urllib.parse import urlparse

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from adapters.record import drop_nulls, is_blank, join_places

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


def fill_blank_fields(board, jobs, fields, lookup):
    """Last-resort fallback, in place: each job with one of `fields` blank and a title
    the advisory `board["title_ok"]` says could pass the filters gets `lookup(job)`, a
    dict of the values its source has. That is one request per job, however many fields
    are blank, so a pause follows each. A field that already has a value is left
    untouched. `lookup` returns {} rather than raising when its source fails, so the
    fallback can't sink a board."""
    title_ok = board.get("title_ok") or (lambda _t: True)
    for job in jobs:
        blank = [f for f in fields if is_blank(job[f])]
        if blank and title_ok(job["title"]):
            found = lookup(job)
            job.update((f, found.get(f, "")) for f in blank)
            polite_sleep(0.5)


def fill_blank_locations(board, jobs, lookup):
    """`fill_blank_fields` for the location alone: `lookup(job)` returns the location
    itself, or "" when its source fails."""
    fill_blank_fields(board, jobs, ("location",), lambda job: {"location": lookup(job)})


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
                stopped_at=None, pages=None, unplaced=0):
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
      - `unplaced`: jobs the adapter kept but couldn't give a location, a date or
        both, because their row didn't match the columns the site declares, or
        nothing declares which text in a location or date cell is the value, or a date
        cell's text isn't a date in the format the site declares.

    A search run more than once (one per keyword) reports each run; the reports add up."""
    report = board.get("report_read")
    if report:
        report(read=read, total=total, estimate=estimate, unreadable=unreadable, limit=limit,
               stopped_at=stopped_at, pages=pages, unplaced=unplaced)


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


_LD_JSON = re.compile(
    r"<script[^>]*\btype\s*=\s*[\"']?application/ld\+json[^>]*>(.*?)</script\s*>",
    re.IGNORECASE | re.DOTALL)


_JS_ESCAPE = re.compile(r"\\(?:x([0-9a-fA-F]{2})|u([0-9a-fA-F]{4})|(.))", re.S)


def js_unescape(s):
    """The value of a JS string literal, given what's between its quotes: `\\xNN` and
    `\\uNNNN` give their character, and any other escaped character stands for itself."""
    return _JS_ESCAPE.sub(lambda m: chr(int(m.group(1) or m.group(2), 16))
                          if (m.group(1) or m.group(2)) else m.group(3), s)


def page_html(url):
    """The HTML of the page at `url`, read as UTF-8 when it declares no charset.
    Raises when the page fails."""
    resp = HTTP.get(url, headers={"User-Agent": BROWSER_UA}, timeout=TIMEOUT)
    resp.raise_for_status()
    if "charset" not in resp.headers.get("Content-Type", "").lower():
        resp.encoding = "utf-8"  # requests would read an undeclared charset as Latin-1
    return resp.text


def job_page_html(job, board):
    """`page_html` of the job's own page. "" without a request for a job with the
    board's URL, which make_job gives a posting with no link of its own: that page is
    the listing."""
    if job["url"] == (board.get("url") or "").strip():
        return ""
    return page_html(job["url"])


def ld_posting(page):
    """The first schema.org JobPosting in `page`'s ld+json, or {} when it has none."""
    for block in _LD_JSON.findall(page):
        try:
            data = drop_nulls(json.loads(block))
        except ValueError:
            continue  # a malformed block: a later one may still hold the posting
        for posting in _job_postings(data):
            return posting
    return {}


def ld_location(posting):
    """The places in a JobPosting's `jobLocation`, as text, or "" when it has none."""
    places = posting.get("jobLocation")
    return join_places("; ", map(_ld_place_text,
                                 places if isinstance(places, list) else [places]))


def _ld_place_text(place):
    """A jobLocation Place as text. schema.org allows the Place, or its address, to
    be a plain string instead of an object. iCIMS pads unknown parts with the literal
    "UNAVAILABLE"."""
    addr = place.get("address") if isinstance(place, dict) else place
    if isinstance(addr, str):
        return addr.strip()
    if not isinstance(addr, dict):
        return ""
    parts = [_ld_text(addr.get(k))
             for k in ("addressLocality", "addressRegion", "addressCountry")]
    return join_places(", ", (p for p in parts if p != "UNAVAILABLE"))


def _ld_text(value):
    """An address part as text; region and country may be {"name": ...} objects."""
    if isinstance(value, dict):
        value = value.get("name")
    return value.strip() if isinstance(value, str) else ""


def ld_description(page):
    """The description of the first schema.org JobPosting in `page`'s ld+json, as
    plain text, or "" when it has none. For a hook that has the page already."""
    description = ld_posting(page).get("description")
    return html_to_text(description) if isinstance(description, str) else ""


def page_description(url):
    """The description of the first schema.org JobPosting in the page at `url`, as
    plain text, or "" when the page has none."""
    return ld_description(page_html(url))


def job_page_description(job, board):
    """`page_description` of the job's own page (`job_page_html`): a `describe` hook for
    a type whose job pages carry a JobPosting."""
    return ld_description(job_page_html(job, board))


def _job_postings(node):
    """The JobPosting objects in ld+json `node`, in order: `node` itself, the entries
    of a list, or those of an `@graph`."""
    if isinstance(node, list):
        for entry in node:
            yield from _job_postings(entry)
    elif isinstance(node, dict):
        kind = node.get("@type")
        if kind == "JobPosting" or (isinstance(kind, list) and "JobPosting" in kind):
            yield node
        yield from _job_postings(node.get("@graph"))


def has_class(attrs, name):
    """Whether an element's `attrs` (as `elements_html` passes them) list the class
    `name`, as one whole class: "job-description" is not "well-job-description"."""
    return name in (attrs.get("class") or "").split()


# Elements with no content: one matched holds its value in an attribute, and opening it
# must not start an element that never closes.
_VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta",
              "source", "track", "wbr"}


class _Elements(HTMLParser):
    """Collects the inner HTML of each element `match(tag, attrs)` accepts, as written:
    the element's own tag name is counted open and closed, so a <div> nested in a
    matched <div> doesn't end it early. One inside another is part of the outer."""

    def __init__(self, match):
        super().__init__(convert_charrefs=False)
        self.match, self.found, self._tag, self._depth, self._buf = match, [], None, 0, []

    def handle_starttag(self, tag, attrs):
        if self._tag is None:
            if tag not in _VOID_TAGS and self.match(tag, dict(attrs)):
                self._tag, self._depth, self._buf = tag, 1, []
            return
        if tag == self._tag:
            self._depth += 1
        self._buf.append(self.get_starttag_text())

    def handle_startendtag(self, tag, attrs):
        if self._tag is not None:
            self._buf.append(self.get_starttag_text())

    def handle_endtag(self, tag):
        if self._tag is None:
            return
        if tag == self._tag:
            self._depth -= 1
            if not self._depth:
                self.found.append("".join(self._buf))
                self._tag = None
                return
        self._buf.append(f"</{tag}>")

    def handle_data(self, data):
        if self._tag is not None:
            self._buf.append(data)

    def handle_entityref(self, name):
        self.handle_data(f"&{name};")

    def handle_charref(self, name):
        self.handle_data(f"&#{name};")


def elements_html(page, match):
    """The inner HTML of each element in `page` that `match(tag, attrs)` accepts, in page
    order: `tag` is the lower-cased tag name and `attrs` a dict of its attributes (None
    for one written without a value). For a job page that marks its description by
    markup; `has_class` matches a class. An element with no content (<meta>, <input>)
    is never matched, and one inside a matched element is part of it."""
    parser = _Elements(match)
    parser.feed(page or "")
    parser.close()
    return parser.found


def element_text(page, match):
    """`html_to_text` of the first element `elements_html(page, match)` finds, or ""
    when there is none."""
    found = elements_html(page, match)
    return html_to_text(found[0]) if found else ""


# Tags that start a new paragraph, or a new line inside a list, a table row or a
# definition list. A list item starts a line that opens with "- ".
_PARAGRAPH_TAGS = {"p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "dl",
                   "table", "section", "article", "header", "footer", "blockquote",
                   "pre", "hr", "main", "aside", "figure", "form"}
_LINE_TAGS = {"br", "tr", "dt", "dd"}
_CELLS = {"td", "th"}  # kept apart by a space
_LISTS = {"ul", "ol"}
_SKIPPED = {"script", "style", "template", "noscript"}


class _Text(HTMLParser):
    """Collects an HTML fragment's text, one paragraph or line at a time. A tag asks for
    a break before the next text: a line break (1) or a paragraph break (2). Requests
    in a row merge into the largest, so nesting (<li><p>) or empty paragraphs don't
    stack blank lines, except that <br>s add up: <br><br> is a paragraph break."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.pending = 0  # newlines owed before the next text
        self.lists = 0  # how many lists deep: inside one, a paragraph is just a line
        self.skipping = 0  # how many skipped tags deep (script, style)
        self.bullet = False  # a list item opened; its first text gets the "- "

    def handle_starttag(self, tag, attrs):
        if tag in _SKIPPED:
            self.skipping += 1
        elif tag == "br":
            self.pending = min(self.pending + 1, 2)
        elif tag == "li":
            self._break(1)
            self.bullet = True
        elif tag in _CELLS:
            self.handle_data(" ")
        else:
            self._block(tag)
        if tag in _LISTS:
            self.lists += 1

    def handle_endtag(self, tag):
        if tag in _LISTS:
            self.lists = max(0, self.lists - 1)
        if tag in _SKIPPED:
            self.skipping = max(0, self.skipping - 1)
        elif tag == "li":
            self.bullet = False
        elif tag != "br":  # </br> is a typo for <br>, not a second break
            self._block(tag)

    def _block(self, tag):
        if tag in _LINE_TAGS or (tag in _PARAGRAPH_TAGS and self.lists):  # nested lists too
            self._break(1)
        elif tag in _PARAGRAPH_TAGS:
            self._break(2)

    def _break(self, newlines):
        self.pending = max(self.pending, newlines)

    def handle_data(self, data):
        if self.skipping:
            return
        text = re.sub(r"\s+", " ", data)  # \s takes in the &nbsp; character too
        if not text.strip():
            if not self.pending:
                self.parts.append(text)  # a space between two inline words
            return
        if self.pending:
            self.parts.append("\n" * self.pending if self.parts else "")
            self.pending = 0
        if self.bullet:
            text = "- " + text.lstrip()
            self.bullet = False
        self.parts.append(text)


def html_to_text(html):
    """`html` as plain text, stdlib only: paragraphs (and headings) separated by a blank
    line, list items (nested ones too) as lines starting "- ", <br> as a line break,
    table cells kept apart by a space, entities decoded,
    runs of whitespace collapsed, script and style dropped. Plain text passes through
    with its whitespace collapsed."""
    parser = _Text()
    parser.feed(html or "")
    parser.close()
    return "\n".join(" ".join(line.split()) for line in "".join(parser.parts).split("\n")).strip()


def sections_text(sections):
    """`html_to_text` of a description a site sends in parts: `sections` is
    `(heading, html)` pairs in page order, a blank heading for a part shown without one.
    A part with no text is left out, heading and all."""
    parts = []
    for heading, body in sections:
        if is_blank(html_to_text(body)):
            continue
        if not is_blank(heading):
            parts.append(f"<h3>{escape(heading)}</h3>")
        parts.append(f"<div>{body}</div>")
    return html_to_text("".join(parts))
