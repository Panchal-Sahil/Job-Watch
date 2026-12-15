"""iCIMS ATS adapter: classic portal (*.icims.com) and careers-home SPA (vanity domains).

Two products behind one `icims` type, chosen by host. A <sub>.icims.com host is
the classic HTML portal: every search page is fetched and filtered locally, with
the board URL's query string kept. A white-labeled vanity domain
(careers.amd.com, www.pepsicojobs.com, ...) runs the newer careers-home SPA,
whose /api/jobs endpoint searches by keyword like Phenom and Eightfold: each term
in the board's `"query"` (else the top-level `query_terms`) is one search, and no
terms means one empty search for the whole site.
"""

import html
import json
import re
from datetime import datetime
from urllib.parse import parse_qsl, urlparse

from adapters.common import BROWSER_UA, new_session, polite_sleep, TIMEOUT, name_from_slug

_HOME_PAGE_SIZE = 100  # sent as `limit`; server default is 10

_CARD = re.compile(r'<li class="iCIMS_JobCardItem">(.*?)</li>', re.S)
_HREF = re.compile(r'href="([^"]*?/jobs/(\d+)/[^"]*?)"')
_TITLE = re.compile(r"<h3[^>]*>\s*(.*?)\s*</h3>", re.S)
# Card layouts vary between tenants. Header layout: matched by label.
_LOC = re.compile(
    r'field-label">(?:Job Locations|Location)</span>\s*<span\s*>\s*(.*?)\s*</span>', re.S
)
# additionalFields <dt>/<dd> layout (also the job page): the label is tenant-chosen
# ("City", "State", "Location Name", ...), but every location <dt> carries the
# map-marker glyph. Several such fields (City + State) are joined in order.
_MARKER_LOC = re.compile(
    r'<dt[^>]*>\s*<span[^>]*map-marker[^>]*>(?:(?!</dt>).)*</dt>\s*'
    r'<dd[^>]*>\s*<span[^>]*>\s*(.*?)\s*</span>',
    re.S,
)
_LD_JSON = re.compile(
    r'<script[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', re.S
)
_POSTED = re.compile(r'Posted Date</(?:span|dt)>.*?<span title="([^"]*)"', re.S)
_PAGES = re.compile(r"Page\s+\d+\s+of\s+(\d+)")
_TAGS = re.compile(r"<[^>]+>")


def _clean(text):
    return html.unescape(_TAGS.sub("", text)).strip()


def _location(fragment):
    m = _LOC.search(fragment)
    header = _clean(m.group(1)) if m else ""
    return header or ", ".join(v for v in map(_clean, _MARKER_LOC.findall(fragment)) if v)


def _ld_location(page_html):
    """jobLocation addresses from the job page's JSON-LD; iCIMS pads unknown parts
    with the literal "UNAVAILABLE"."""
    places = []
    for blob in _LD_JSON.findall(page_html):
        try:
            data = json.loads(blob)
        except ValueError:
            continue
        for node in _ld_nodes(data):
            locs = node.get("jobLocation")
            for place in locs if isinstance(locs, list) else [locs] if locs else []:
                text = _ld_place_text(place)
                if text:
                    places.append(text)
    return "; ".join(places)


def _ld_nodes(data):
    """Every object in a JSON-LD blob: it may be one node, a list, or @graph."""
    if isinstance(data, list):
        for item in data:
            yield from _ld_nodes(item)
    elif isinstance(data, dict):
        yield data
        yield from _ld_nodes(data.get("@graph"))


def _ld_place_text(place):
    """A jobLocation Place as text. schema.org allows the Place, or its address, to
    be a plain string instead of an object."""
    addr = place.get("address") if isinstance(place, dict) else place
    if isinstance(addr, str):
        return addr.strip()
    if not isinstance(addr, dict):
        return ""
    parts = [_ld_text(addr.get(k))
             for k in ("addressLocality", "addressRegion", "addressCountry")]
    return ", ".join(p for p in parts if p and p != "UNAVAILABLE")


def _ld_text(value):
    """An address part as text; region and country may be {"name": ...} objects."""
    if isinstance(value, dict):
        value = value.get("name")
    return value.strip() if isinstance(value, str) else ""


def _job_page_location(sess, url):
    """Location from the job's own page, for tenants whose cards omit it. A failed
    fetch just leaves the location blank rather than sinking the board."""
    try:
        r = sess.get(url, params={"in_iframe": "1"}, timeout=TIMEOUT)
    except OSError:  # requests.RequestException is an OSError
        return ""
    if not r.ok:
        return ""
    return _location(r.text) or _ld_location(r.text)


def _norm_date(raw):
    raw = raw.strip()
    try:
        return datetime.strptime(raw.split()[0], "%m/%d/%Y").strftime("%Y-%m-%d")
    except (ValueError, IndexError):
        return raw


def _parse_cards(page_html, namespace, company):
    jobs = []
    for card in _CARD.findall(page_html):
        href = _HREF.search(card)
        if not href:
            continue
        jid = href.group(2)
        url = href.group(1).split("?")[0].removesuffix("/login")
        title = _TITLE.search(card)
        posted = _POSTED.search(card)
        jobs.append({
            "id": f"icims:{namespace}:{jid}",
            "title": _clean(title.group(1)) if title else "",
            "location": _location(card),
            "posted": _norm_date(posted.group(1)) if posted else "",
            "url": url,
            "company": company,
        })
    return jobs


def _fetch_careers_home(board):
    """Pages /api/jobs on a vanity-domain careers-home SPA."""
    host = urlparse(board["url"]).netloc
    company = board.get("name", host)
    namespace = host  # stable id namespace — client_code isn't on every row
    api = f"https://{host}/api/jobs"
    sess = new_session()
    sess.headers.update({"User-Agent": BROWSER_UA, "Accept": "application/json"})

    terms = board.get("query") or [""]
    if isinstance(terms, str):
        terms = [terms]

    by_id = {}
    for term in terms:
        page = 1
        while True:
            params = {"page": page, "limit": _HOME_PAGE_SIZE}
            if term:
                params["keywords"] = term
            r = sess.get(api, params=params, timeout=TIMEOUT)
            r.raise_for_status()
            data = r.json()
            rows = data.get("jobs", [])
            for row in rows:
                jd = row.get("data", {})
                jid = jd.get("req_id") or jd.get("slug")
                job_url = f"https://{host}/jobs/{jid}"
                by_id[jid] = {
                    "id": f"icims:{namespace}:{jid}",
                    "title": (jd.get("title") or "").strip(),
                    "location": (jd.get("full_location") or jd.get("location_name") or "").strip(),
                    "posted": (jd.get("posted_date") or "")[:10],
                    "url": job_url,
                    "company": company,
                }
            total = data.get("totalCount") or 0
            if len(rows) < _HOME_PAGE_SIZE or page * _HOME_PAGE_SIZE >= total or page > 200:
                break
            page += 1
    return list(by_id.values())


def fetch_icims(board):
    parsed = urlparse(board["url"])
    host = parsed.netloc
    if not host.endswith(".icims.com"):
        return _fetch_careers_home(board)
    # Strip "careersXX-" prefix for a stable namespace — display name only feeds `company`.
    namespace = re.sub(r"^(?:careers|jobs)[a-z]*-", "", host.split(".")[0])
    company = board.get("name", namespace)
    search = f"https://{host}/jobs/search"

    base_params = dict(parse_qsl(parsed.query))
    base_params["in_iframe"] = "1"  # server-rendered iframe view has the job cards

    sess = new_session()
    sess.headers["User-Agent"] = BROWSER_UA

    first = sess.get(search, params={**base_params, "pr": 0}, timeout=TIMEOUT)
    first.raise_for_status()
    m = _PAGES.search(first.text)
    pages = int(m.group(1)) if m else 1

    jobs = _parse_cards(first.text, namespace, company)
    for pr in range(1, pages):
        r = sess.get(search, params={**base_params, "pr": pr}, timeout=TIMEOUT)
        r.raise_for_status()
        jobs.extend(_parse_cards(r.text, namespace, company))

    # Some tenants leave the location off the card entirely; only the job page has
    # it. One request per job, so ask the advisory title_ok hint first.
    title_ok = board.get("title_ok") or (lambda _t: True)
    for job in jobs:
        if not job["location"] and title_ok(job["title"]):
            job["location"] = _job_page_location(sess, job["url"])
            polite_sleep(0.5)
    return jobs


def probe_entry(url, page_html, slug, on_ats):
    """On *.icims.com the host label names the company (careers-acme -> Acme)."""
    if not on_ats:
        return {}
    label = urlparse(url).netloc.lower().split(".")[0]
    return {"name": name_from_slug(re.sub(r"^(?:careers|jobs)[a-z]*-", "", label))}
