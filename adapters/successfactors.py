"""SAP SuccessFactors (RMK) ATS adapter. Modern CSB JSON API, classic tile fallback.

The board URL's filters apply server-side on both site generations, so a board
narrows to a company's Canada or student jobs by putting that category or facet in
its URL.

Career Site Builder sites (newer) are fetched through their JSON jobs API at
/services/recruiting/v1/jobs. The landing page derives a search from the board URL
and declares it in `appParams`; the adapter sends that same category, facet
filters, keywords and location (`_page_filters`). Locations come from the standard
fields, else from the location-like fields the page itself shows on result cards
(`jobResultsCardFields`, e.g. a custom "Primary City" plus "Country/Region").
Replicas behind the API order the same jobs differently, so the adapter re-pages
up to `_MAX_PASSES` times until it has every job `totalJobs` declares. A page with
no jobs ends that pass, not the board: past its end the API leaves out
`jobSearchResult` and still declares the real total, but an empty page's total is
not trusted anyway (common.latest_total); a board that shrank re-declares its new
one on the next pass. A later page with neither key is no job list. An empty row
(null, "", [] or false), or one that isn't a posting object, counts as received but
unreadable; no further pass would read it either.

A site whose page 0 isn't that API's JSON falls back to the classic
tile-search-results endpoint, with the board URL's query string kept intact.
Classic tile search breaks sort ties differently per `startrow` window and wraps to
page 0 past its end, so each pass pages up to the total the search page declares
(`jobRecordsFound`, else the "Results 1 - 25 of N" label), under up to four sort
orders (`_CLASSIC_SORTS`) until every job has been seen. A tile that won't parse
counts as received but unreadable.

Either generation reports the read (common.report_read) once, after its last pass,
so a board still short of its total keeps its jobs and reports the gap. It fails
the board on a page that won't fetch or isn't a job list, or a classic search page
that declares no total while it serves tiles or after the first sort order.

The inbox step's description (`describe`) comes from the job's own page, which both
generations render the same way: no ld+json, but schema.org microdata, where each
element with `itemprop="description"` is one section of the description. A classic
page has one; a modern page has several (OPG: posting end date, overview, values),
joined as paragraphs. A closed posting's page has none: CSB serves it empty and
classic redirects to an error page (OPG, CN, Hydro One, OEB, 2026-12-20).
"""

import html
import json
import math
import re
from html.parser import HTMLParser
from urllib.parse import quote, unquote, urlparse

import requests

from adapters.common import (BROWSER_UA, declared_total, html_to_text, HTTP, latest_total,
                             new_session, polite_sleep, report_read, TIMEOUT)
from adapters.record import drop_nulls, is_blank, join_places, make_job

CA_PROV = {"ON", "BC", "QC", "AB", "MB", "SK", "NS", "NB", "NL", "PE", "YT", "NT", "NU"}

# CSB maps location onto an arbitrary custom field per site.
_MODERN_LOC_KEYS = ("jobLocationShort", "displayLocation", "location", "city",
                    "mfield1", "mfield2", "mfield3")
_LOC_LIKE = re.compile(r"[A-Za-z].*,\s*[A-Z]{2}\b")

# Replicas behind the jobs API order "recent" (and the default) differently, so
# one pass skips jobs; "date" only swaps ties, and live boards reach totalJobs in
# one or two passes with it. Four passes leave headroom.
_SORT = "date"
_MAX_PASSES = 4
_PAGE_SIZE = 10  # what the jobs API serves; the request can't choose it

# The page declares its own result-card fields; some sites keep location only in
# custom ones (HCL: custprimecity + custCountryRegion), which no fixed key list covers.
_CARD_FIELD = re.compile(r"jobResultsCardFields\.push\(\s*\{(.*?)\}\s*\)", re.S)
_CARD_LOC_RANK = (("city", 0), ("locat", 0), ("country", 2),
                  ("state", 1), ("province", 1), ("region", 1))


def _card_location_keys(page_html):
    """Location-like card fields declared on the page, city before country."""
    ranked = []
    for block in _CARD_FIELD.findall(page_html):
        fid = re.search(r'fieldId:\s*"([^"]+)"', block)
        label = re.search(r'label:\s*"([^"]*)"', block)
        if not fid:
            continue
        text = f"{fid.group(1)} {label.group(1) if label else ''}".lower()
        rank = next((r for word, r in _CARD_LOC_RANK if word in text), None)
        if rank is not None:
            ranked.append((rank, fid.group(1)))
    return [fid for _, fid in sorted(ranked, key=lambda x: x[0])]


def _modern_location(resp, card_keys=()):
    """Best-effort location from a modern-API job. Strips embedded HTML.
    `card_keys` (from _card_location_keys) are the last resort."""
    def clean(val):
        vals = val if isinstance(val, list) else [val]
        out = []
        for v in vals:
            v = re.sub(r"<[^>]+>", " ", str(v))
            v = re.sub(r"\s+", " ", v).strip().strip(",").strip()
            if v:
                out.append(v)
        return list(dict.fromkeys(out))

    for key in _MODERN_LOC_KEYS:
        if resp.get(key):
            vals = clean(resp[key])
            if vals:
                return join_places("; ", vals)
    for val in resp.values():
        if isinstance(val, list) and val and all(isinstance(v, str) for v in val):
            vals = clean(val)
            if vals and any(_LOC_LIKE.search(v) for v in vals):
                return join_places("; ", vals)
    vals = [v for key in card_keys if resp.get(key) for v in clean(resp[key])]
    return join_places(", ", dict.fromkeys(vals))


def _detect_locale(html):
    """Extract locale from the page's html lang attribute; fall back to en_US."""
    m = re.search(r'<html[^>]*\blang=["\']?([a-zA-Z]{2}[_-][a-zA-Z]{2})', html)
    return m.group(1).replace("-", "_") if m else "en_US"


# The landing page renders the board URL's filters into `var appParams = {...}`
# as JS string literals (facetFilters \x-escaped JSON).
_APP_PARAMS = re.compile(r"var\s+appParams\s*=\s*\{(.*?)\};", re.S)
_JS_ESCAPE = re.compile(r"\\(?:x([0-9a-fA-F]{2})|u([0-9a-fA-F]{4})|(.))", re.S)


def _js_unescape(s):
    return _JS_ESCAPE.sub(lambda m: chr(int(m.group(1) or m.group(2), 16))
                          if (m.group(1) or m.group(2)) else m.group(3), s)


def _page_filters(page_html):
    """Search filters the page declares in appParams, typed for the jobs API.
    Unset ones are omitted: the API answers HTML to an empty or string categoryId.
    They are sent back to the site, so they stay as the page wrote them: no drop_nulls."""
    block = _APP_PARAMS.search(page_html)
    if not block:
        return {}
    params = {}
    for m in re.finditer(r"\b(\w+)\s*:\s*(?:\"((?:[^\"\\]|\\.)*)\"|'((?:[^'\\]|\\.)*)')",
                         block.group(1)):
        params[m.group(1)] = _js_unescape(m.group(2) if m.group(2) is not None
                                          else m.group(3)).strip()
    out = {}
    if params.get("categoryId", "").isdigit():
        out["categoryId"] = int(params["categoryId"])
    try:
        facets = json.loads(params.get("facetFilters") or "{}")
    except ValueError:
        facets = None
    if isinstance(facets, dict) and facets:
        out["facetFilters"] = facets
    for key in ("keywords", "location"):
        if params.get(key):
            out[key] = params[key]
    return out


def _fetch_modern(board, netloc, company):
    """Returns job list, or None if this isn't a modern template (caller falls back)."""
    sess = new_session()
    sess.headers["User-Agent"] = BROWSER_UA
    try:
        resp = sess.get(board["url"], timeout=TIMEOUT)  # warm cookies
    except requests.RequestException:
        return None
    locale = _detect_locale(resp.text)
    card_keys = _card_location_keys(resp.text)
    filters = _page_filters(resp.text)
    api = f"https://{netloc}/services/recruiting/v1/jobs"

    def post(page):
        """The page's JSON as the site sent it, or None when it isn't a JSON object."""
        body = json.dumps({"keywords": "", "locale": locale, "location": "",
                           "pageNumber": page, "sortBy": _SORT, **filters})
        r = sess.post(api, headers={"Content-Type": "application/json"},
                      data=body, timeout=TIMEOUT)
        if not r.ok:
            return None
        try:
            data = r.json()
        except ValueError:
            return None
        return data if isinstance(data, dict) else None

    def decode(page):
        """(rows the page sent, the page after drop_nulls). An empty row is gone from
        the decoded page but was still received, so it counts toward the total."""
        return len(page.get("jobSearchResult") or []), drop_nulls(page)

    jobs, seen = [], set()

    def collect(received, data):
        """Keep the decoded page's new jobs. Returns how many of its `received` rows
        couldn't be read: the empty ones drop_nulls took out, and any row or posting
        that isn't an object."""
        readable = 0
        for item in data.get("jobSearchResult") or []:
            row = (item.get("response") or {}) if isinstance(item, dict) else None
            if not isinstance(row, dict):
                continue
            readable += 1
            jid = row.get("id")
            url_title = row.get("unifiedStandardTitle") or "untitled"
            job = make_job(
                board, f"sf:{netloc}", jid,
                title=html.unescape(str(row.get("unifiedStandardTitle")
                                        or row.get("urlTitle") or "")),
                location=_modern_location(row, card_keys),
                posted=row.get("unifiedStandardStart"),
                url=(f"https://{netloc}/job/{quote(str(url_title))}/{jid}-{locale}"
                     if not is_blank(jid) else ""),
                company=company,
            )
            if job["id"] not in seen:
                seen.add(job["id"])
                jobs.append(job)
        return received - readable

    # Page 0 decides the path: any failure here means "not a modern site".
    try:
        first = post(0)
    except requests.RequestException:
        return None
    if first is None or "jobSearchResult" not in first:
        return None
    page_size, data = decode(first)
    if not page_size:
        if data.get("totalJobs"):
            raise RuntimeError(f"SuccessFactors {netloc}: page 0 has no jobs")
        return []
    total = declared_total(data.get("totalJobs"), page_size, _PAGE_SIZE)
    if not isinstance(total, int):
        raise RuntimeError(f"SuccessFactors {netloc}: page 0 has no totalJobs")
    # Replicas order the same jobs differently, so one pass can repeat some jobs
    # and skip others: re-page until every job totalJobs declares has been seen.
    # Each pass meets the board's unreadable rows again, so the most one pass met
    # count. A board still short after the last pass keeps its jobs and reports it.
    unreadable = unreadable_this_pass = collect(page_size, data)
    for pass_no in range(_MAX_PASSES):
        page = 1 if pass_no == 0 else 0
        if pass_no:
            unreadable_this_pass = 0
        while page < math.ceil(total / page_size):  # total can move mid-fetch
            polite_sleep(0.3)
            sent = post(page)
            # Past the end the page still declares totalJobs; with neither key it is
            # no job list at all (an error answered as JSON).
            if sent is None or not {"jobSearchResult", "totalJobs"} & sent.keys():
                raise RuntimeError(f"SuccessFactors {netloc}: page {page} failed")
            received, data = decode(sent)
            # An empty page keeps the total before it, so one declaring 0 can't hide a
            # gap; a board that shrank re-declares its new total on the next pass.
            total = latest_total(total, data.get("totalJobs"), received)
            if not received:  # ends this pass; the next one may find what it missed
                break
            unreadable_this_pass += collect(received, data)
            page += 1
        unreadable = max(unreadable, unreadable_this_pass)
        if len(seen) + unreadable >= total:
            break
    report_read(board, read=len(seen) + unreadable, total=total, unreadable=unreadable)
    return jobs


def fetch_successfactors(board):
    parsed = urlparse(board["url"])
    company = board.get("name", parsed.netloc)
    jobs = _fetch_modern(board, parsed.netloc, company)
    if jobs is not None:
        return jobs
    return _fetch_classic(board, parsed, company)


# Classic RMK breaks sort ties per startrow window, so overlapping windows disagree
# and one offset pass repeats some jobs and skips others, whatever the sort column.
# Each pass pages under another order until every job the search page declares has
# been seen. Past its end the tile search wraps to page 0 instead of answering
# empty, so a pass stops at that total, never "when the page is empty".
_CLASSIC_SORTS = (("referencedate", "desc"), ("referencedate", "asc"),
                  ("sort_title", "asc"), ("sort_location", "asc"))
# Two search-page layouts declare the count: the "More results" one in its embedded
# config, the paged table one in its label ("Results 1 – 25 of 1,348").
_RECORDS_FOUND = re.compile(r'jobRecordsFound:\s*parseInt\(\s*"(\d+)"\s*\)')
_PAGINATION_LABEL = re.compile(r'class="paginationLabel"[^>]*>(.*?)</span>', re.S)
_TILE = re.compile(r'<li class="job-tile.*?</li>', re.S)
_TILE_FIELDS = re.compile(
    r'<li class="job-tile job-id-(\d*).*?data-url="([^"]*)".*?'
    r'section-title title"[^>]*>(.*?)</span>', re.S)
_TILE_LOCATION = re.compile(r'class="[^"]*job-location[^"]*"[^>]*>(.*?)</span>', re.S)


def _declared_total(page_html):
    """Jobs the search page declares, or None when it declares none, which is how
    an empty search renders in the table layout."""
    found = _RECORDS_FOUND.search(page_html)
    if found:
        return int(found.group(1))
    label = _PAGINATION_LABEL.search(page_html)
    counts = re.findall(r"<b>([^<]*)</b>", label.group(1)) if label else []
    digits = re.sub(r"\D", "", counts[-1]) if counts else ""
    return int(digits) if digits else None


def _parse_tile(board, tile, netloc, company):
    m = _TILE_FIELDS.search(tile)
    if not m:
        return None
    jid, data_url, title = m.group(1), m.group(2), m.group(3)
    ml = _TILE_LOCATION.search(tile)
    if ml:
        location = re.sub(r"<[^>]+>|\s+", " ", ml.group(1)).strip()
    else:  # TELUS-style: recover City+PROV from slug
        parts = unquote(data_url).split("/job/")[-1].rsplit("/", 2)[0].split("-")
        city = parts[0] if parts else ""
        prov = next((p for p in reversed(parts) if p in CA_PROV), "")
        location = f"{city}, {prov}" if prov else city
    return make_job(board, f"sf:{netloc}", jid,
                    title=html.unescape(re.sub(r"<[^>]+>|\s+", " ", title)),
                    location=html.unescape(location),
                    url=f"https://{netloc}{data_url}" if data_url else "",
                    company=company)


def _fetch_classic(board, parsed, company):
    """Classic RMK tile endpoint, paged against the total its search page declares."""
    path = re.sub(r"/(search|searchjobs|SearchJobs)/?$", "/tile-search-results/",
                  parsed.path, flags=re.I)
    if "tile-search-results" not in path:
        path = path.rstrip("/") + "/tile-search-results/"
    netloc, query = parsed.netloc, parsed.query
    base = f"https://{netloc}{path}"
    search_url = f"https://{netloc}{re.sub(r'tile-search-results/?$', 'search/', path)}"
    ua = {"User-Agent": BROWSER_UA}

    def get(url):
        r = HTTP.get(url, headers=ua, timeout=TIMEOUT)
        r.raise_for_status()
        return r.text

    def declared():
        return _declared_total(get(f"{search_url}?{query}" if query else search_url))

    def tiles(sort, direction, startrow):
        params = "&".join(p for p in (query, f"sortColumn={sort}",
                                      f"sortDirection={direction}",
                                      f"startrow={startrow}") if p)
        return _TILE.findall(get(f"{base}?{params}"))

    # A tile that won't parse is still a posting received. Overlapping windows can
    # show it twice in one sort order, so it is known by its markup there; its markup
    # may differ under another order, so the most any one order met is the count.
    jobs, unreadable_by_sort = {}, []

    def collect(page):
        for tile in page:
            job = _parse_tile(board, tile, netloc, company)
            if not job:
                unreadable_by_sort[-1].add(tile)
            elif job["id"] not in jobs:
                jobs[job["id"]] = job

    def unreadable():
        return max((len(tiles) for tiles in unreadable_by_sort), default=0)

    def received():
        """Postings received so far, readable or not."""
        return len(jobs) + unreadable()

    total = declared()
    if total is None:
        if tiles(*_CLASSIC_SORTS[0], 0):
            raise RuntimeError(f"SuccessFactors {netloc}: search page declares no total")
        return []
    for sort, direction in _CLASSIC_SORTS:
        unreadable_by_sort.append(set())
        startrow = 0
        while startrow < total:
            page = tiles(sort, direction, startrow)
            if not page:
                break
            collect(page)
            startrow += len(page)
            polite_sleep(0.3)
        if received() >= total:
            break
        total = declared()  # the board can change mid-fetch
        if total is None:
            raise RuntimeError(f"SuccessFactors {netloc}: search page declares no total "
                               f"after {len(jobs)} jobs")
        if received() >= total:
            break
    report_read(board, read=received(), total=total, unreadable=unreadable())
    return list(jobs.values())


# Elements with no content: an itemprop on one of these holds its value in an
# attribute, and opening one must not start a section that never closes.
_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta",
         "source", "track", "wbr"}


class _Descriptions(HTMLParser):
    """Collects the inner HTML of each element whose itemprop lists "description", as
    written: the element's own tag name is counted open and closed, so the spans nested
    in a description span don't end it early. One inside another is part of the outer."""

    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.sections, self._tag, self._depth, self._buf = [], None, 0, []

    def handle_starttag(self, tag, attrs):
        if self._tag is None:
            itemprop = (dict(attrs).get("itemprop") or "").split()
            if "description" in itemprop and tag not in _VOID:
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
                self.sections.append("".join(self._buf))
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


def describe(job, board):
    """The job's description, from its job page's microdata (module docstring): each
    section as plain text, a blank line between them. "" without a request for a job
    with the board's URL (no link of its own), and for a page with no description.
    Raises when the page fails."""
    if job["url"] == (board.get("url") or "").strip():
        return ""
    resp = HTTP.get(job["url"], headers={"User-Agent": BROWSER_UA}, timeout=TIMEOUT)
    resp.raise_for_status()
    if "charset" not in resp.headers.get("Content-Type", "").lower():
        resp.encoding = "utf-8"  # requests would read an undeclared charset as Latin-1
    parser = _Descriptions()
    parser.feed(resp.text)
    parser.close()
    return "\n\n".join(text for text in map(html_to_text, parser.sections) if text)
