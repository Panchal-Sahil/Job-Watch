"""Oracle Recruiting Cloud (Candidate Experience) ATS adapter.

Reads the Candidate Experience REST API (recruitingCEJobRequisitions, clean JSON)
for the site named by the board URL's /sites/<SITE>/ path, or by `"site"`.

A vanity domain (e.g. jobs.nokia.com) proxies only the UI, not /hcmRestApi. For
one, the adapter reads the real *.oraclecloud.com backend out of the vanity page
before the first API call. A board can pin that backend as `"host"`; probe does
this, and it saves the extra page fetch. When an *.oraclecloud.com host (pinned or
from the URL) answers HTML instead of JSON (a stale pod), the adapter reads the
backend from the board URL's page once and retries. A site that is down answers HTML too
(JP Morgan Chase, 2026-12-24: a 302 with no redirect to follow, titled "Unplanned
Outage"), so when no other host turns up, or on a later page, the error says what the site
sent (`_web_page_error`).

Page 0 settles the host and the total; the pages that total calls for are then
fetched at once across a shared pool. The read is reported (common.report_read)
against the latest `TotalJobsCount`: the one on the last page, in offset order, that
had postings (a page past the end declares 0). A total that grows mid-read fetches no
extra pages; the board is reported short instead. Postings are counted by their
`Id`; a row that isn't a posting object counts as received but unreadable. Some
boards declare a posting or two more than any sort or page size lists (DTCC 398,
listing 397; seen 2026-12-20): jobwatch.IGNORED_GAP keeps that from printing.

The inbox step's description (`describe`) comes from the requisition-details finder
(recruitingCEJobRequisitionDetails, `ById`). Its description is five HTML fields: the
role's own (external description, responsibilities, qualifications) come first, then
the corporate and organization descriptions; the Internal* ones are not for
candidates. Tenants use those last two for different things (Seaspan: its company
intro, then its security-clearance requirement; Definity: pay and hiring notes, then
its company blurb; Fortinet and Metrolinx left them empty; 2026-12-20), and the JSON
doesn't give the job page's order, so the role reads first. The host is the one in
the job id, which the fetch already resolved, so a vanity board costs no page fetch.
An id the site doesn't have comes back as 200 with no items, raised as not found.
"""

import re
import threading
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

from adapters.common import (BROWSER_UA, HTTP, TIMEOUT, declared_total, distinct_postings,
                             element_text, latest_total, polite_sleep, report_read,
                             sections_text)
from adapters.record import drop_nulls, is_blank, join_places, make_job

# Vanity domains proxy the UI but not /hcmRestApi; the real API host is on
# *.oraclecloud.com, embedded in the page HTML.
_ORACLE_HOST_RE = re.compile(r"[a-z0-9][a-z0-9.-]*\.oraclecloud\.com", re.I)


def extract_oracle_host(html):
    """Real *.oraclecloud.com API host from a vanity page, or None."""
    m = _ORACLE_HOST_RE.search(html or "")
    return m.group(0).lower() if m else None


def _resolve_vanity_host(url):
    """Fetch the vanity page and pull the real `*.oraclecloud.com` API host from it."""
    r = HTTP.get(url, headers={"User-Agent": BROWSER_UA}, timeout=TIMEOUT)
    return extract_oracle_host(r.text)


_PAGE_LIMIT = 200

# Every board has its own *.oraclecloud.com host, so one shared pool is enough —
# no per-host throttling to respect, unlike Workday's pods.
_PAGE_WORKERS = 8
_POOL = None
_POOL_LOCK = threading.Lock()


def _pool():
    global _POOL
    with _POOL_LOCK:
        if _POOL is None:
            _POOL = ThreadPoolExecutor(max_workers=_PAGE_WORKERS, thread_name_prefix="oracle")
        return _POOL


def _rest(host, resource):
    """A Candidate Experience REST resource on `host`."""
    return f"https://{host}/hcmRestApi/resources/latest/{resource}"


def _site(board):
    """The career site the board names: `"site"`, else its URL's /sites/<SITE>/ path."""
    segs = [s for s in urlparse(board["url"]).path.split("/") if s]
    site = board.get("site")
    if not site and "sites" in segs:
        site = segs[segs.index("sites") + 1]
    if not site:
        raise ValueError(f"Could not find Oracle site in URL: {board['url']}")
    return site


def _get_page(host, site, offset):
    finder = (f"findReqs;siteNumber={site},sortBy=POSTING_DATES_DESC,"
              f"limit={_PAGE_LIMIT},offset={offset}")
    params = {"onlyData": "true",
              "expand": "requisitionList.secondaryLocations,flexFieldsFacet.values",
              "finder": finder}
    r = HTTP.get(_rest(host, "recruitingCEJobRequisitions"), headers={"User-Agent": BROWSER_UA},
                 params=params, timeout=TIMEOUT)
    if not r.ok:
        page_error = _web_page_error(r)  # says more than the error status alone
        if page_error:
            raise page_error
    r.raise_for_status()
    return r


def _web_page_error(r):
    """The error for a web page sent in place of job data, giving its HTTP status and
    title, or None when the response isn't a web page."""
    content_type = r.headers.get("Content-Type", "").lower()
    if "charset" not in content_type:
        r.encoding = "utf-8"  # requests would read an undeclared charset as Latin-1
    if "html" not in content_type and not r.text.lstrip().startswith("<"):
        return None
    title = element_text(r.text, lambda tag, attrs: tag == "title")
    quoted = f', "{title}"' if title else ""
    return ValueError(f"site sent a web page, not job data (HTTP {r.status_code}{quoted})")


def _decode(r):
    """The decoded JSON of an API response. Raises ValueError saying what the site sent
    when it isn't JSON."""
    try:
        return r.json()
    except ValueError:
        raise (_web_page_error(r) or ValueError(
            f"site sent an answer that isn't JSON (HTTP {r.status_code})")) from None


def _search_result(data):
    """The one item a page of decoded JSON holds: the postings and their total."""
    return (data.get("items") or [{}])[0] or {}


def _read_page(data):
    """A page of decoded JSON as (rows it had as sent, its readable postings, its total)."""
    result = _search_result(data)
    received = len(result["requisitionList"])
    postings = [p for p in drop_nulls(result)["requisitionList"] if isinstance(p, dict)]
    return received, postings, result.get("TotalJobsCount")


def _fetch_page(host, site, offset):
    """One later page from the pool — host is already settled by page 0."""
    polite_sleep(0.3)
    return _read_page(_decode(_get_page(host, site, offset)))


def _parse_reqs(reqs, board, host, site, company):
    jobs = []
    for p in reqs:
        jid = p.get("Id")
        secondary = (sl.get("Name") for sl in p.get("secondaryLocations") or [])
        jobs.append(make_job(
            board, f"oracle:{host}", jid,
            title=p.get("Title"),
            location=join_places(" ; ", (p.get("PrimaryLocation"), *secondary)),
            posted=(p.get("PostedDate") or "")[:10],
            url=(f"https://{host}/hcmUI/CandidateExperience/en/sites/{site}/job/{jid}"
                 if not is_blank(jid) else ""),
            company=company,
        ))
    return jobs


def fetch_oracle(board):
    """Oracle Recruiting Cloud REST API. Vanity domains need host resolution."""
    parsed = urlparse(board["url"])
    host = board.get("host") or parsed.netloc
    company = board.get("name", host)
    site = _site(board)

    # Non-oraclecloud hosts can't serve /hcmRestApi; resolve upfront.
    tried_resolve = False
    if not host.endswith(".oraclecloud.com"):
        real = _resolve_vanity_host(board["url"])
        tried_resolve = True
        if real:
            host = real

    # Page 0 must be sequential — it settles the host and reports the total.
    while True:
        r = _get_page(host, site, 0)
        try:
            data = _decode(r)
            break
        except ValueError:
            # HTML instead of JSON = stale pod; re-resolve once and retry.
            if tried_resolve:
                raise
            tried_resolve = True
            try:
                real = _resolve_vanity_host(board["url"])
            except OSError:  # requests.RequestException is an OSError
                real = None  # page 0's own error says more than an unreachable page
            if not real or real == host:
                raise
            host = real
    pages = [_read_page(data)]  # (rows as sent, readable postings, total) per page
    first_received, _, first_total = pages[0]
    total = declared_total(first_total, first_received, _PAGE_LIMIT)

    # Total is known — fan remaining pages out in parallel, kept in offset order.
    if first_received:
        pages.extend(_pool().map(lambda off: _fetch_page(host, site, off),
                                 range(_PAGE_LIMIT, total, _PAGE_LIMIT)))

    rows, unreadable, declared = [], 0, None
    for received, postings, value in pages:
        declared = latest_total(declared, value, received)
        rows += postings
        unreadable += received - len(postings)
    report_read(board, read=distinct_postings(rows, "Id") + unreadable, total=declared,
                unreadable=unreadable)
    return _parse_reqs(rows, board, host, site, company)


def probe_entry(url, page_html, slug, on_ats):
    """Vanity domains proxy the UI but not /hcmRestApi — pin the real host."""
    if on_ats:
        return {}
    host = urlparse(url).netloc.lower()
    real = extract_oracle_host(page_html)
    return {"host": real} if real and real != host else {}


# (heading, field) for each part of a requisition's description, in order.
_DESCRIPTION = (("", "ExternalDescriptionStr"),
                ("Responsibilities", "ExternalResponsibilitiesStr"),
                ("Qualifications", "ExternalQualificationsStr"),
                ("", "CorporateDescriptionStr"), ("", "OrganizationDescriptionStr"))


def describe(job, board):
    """The job's description, from the requisition-details finder (module docstring).
    The id is `oracle:<host>:<requisition id>`. Raises when the request fails or finds
    no requisition, and is "" for a posting with no id, which make_job keyed on its
    title and location instead (the "|" between them is never in Oracle's ids)."""
    _, host, req_id = job["id"].split(":", 2)
    if "|" in req_id:
        return ""
    params = {"onlyData": "true", "finder": f'ById;Id="{req_id}",siteNumber={_site(board)}'}
    r = HTTP.get(_rest(host, "recruitingCEJobRequisitionDetails"),
                 headers={"User-Agent": BROWSER_UA}, params=params, timeout=TIMEOUT)
    r.raise_for_status()
    items = drop_nulls(_decode(r))["items"]
    if not items:
        raise LookupError(f"Oracle has no requisition {req_id} on {host}")
    detail = items[0]
    return sections_text((heading, detail.get(field) or "") for heading, field in _DESCRIPTION)
