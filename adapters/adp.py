"""ADP Workforce Now career-center adapter.

Every ADP WFN board lives on one host and is keyed by a client id in the query:

    https://workforcenow.adp.com/mascsr/default/mdf/recruitment/recruitment.html
        ?cid=<uuid>&ccId=19000101_000001&lang=en_CA

The public JSON behind that SPA is the staffing job-requisitions endpoint. It
returns nothing unless `locale` is sent, caps pages at 20 rows whatever `$top`
asks for, and its `$skip` is 1-based (`$skip=0` silently drops a row).

`cid` / `ccId` / `lang` come from the board URL, or from same-named board fields
(probe pins those when it finds an ADP link embedded in a company's own page).
The shared host can't supply a company name, so give each board a `"name"`:
without one, `company` is blank.

The read is reported (common.report_read) against the latest `meta.totalNumber`
from a page with postings, counting distinct `itemID`s: a posting added mid-read
pushes a row onto the next page twice. A row that isn't a posting object counts as received but unreadable.
`_PAGE_CAP` guards against a server that never stops; hitting it with pages left is
reported, not silent.

The inbox step's description (`describe`) comes from the requisition by key,
`job-requisitions/<key>` with the board's query, whose `requisitionDescription` is
HTML. It takes the ExternalJobID a job is keyed on as well as the itemID (Empire Life
and VanderLande, 2026-12-20). An unknown key, or a request without `locale`, comes back
as 200 with an empty requisition (no `itemID`), which is raised as not found.
"""

import html
import re
from urllib.parse import parse_qs, quote, urlencode, urlparse

from adapters.common import (BROWSER_UA, HTTP, TIMEOUT, declared_total,
                             distinct_postings, html_to_text, latest_total, polite_sleep,
                             report_read)
from adapters.record import drop_nulls, is_blank, join_places, make_job

_BASE = "https://workforcenow.adp.com/mascsr/default"
_API = f"{_BASE}/careercenter/public/events/staffing/v1/job-requisitions"
_JOB_PAGE = f"{_BASE}/mdf/recruitment/recruitment.html"
_PAGE_SIZE = 20
_PAGE_CAP = 100  # 2,000 postings — far past any real board; guards a looping server

_HEADERS = {"User-Agent": BROWSER_UA, "Accept": "application/json"}

_EMBED_RE = re.compile(
    r"https?://workforcenow\.adp\.com/mascsr/default/mdf/recruitment/"
    r"recruitment\.html\?[^\"'<>\s]+")


def _board_params(board):
    """(cid, ccId, lang) from pinned board fields, else the board URL's query."""
    q = parse_qs(urlparse(board.get("url", "")).query)

    def pick(key):
        return board.get(key) or (q.get(key) or [""])[0]

    cid = pick("cid")
    if not cid:
        raise ValueError(f"ADP board has no cid: {board.get('url')}")
    return cid, pick("ccId"), pick("lang") or "en_US"


def _cid_and_query(board):
    """(cid, the query every request sends): the API returns nothing without `locale`."""
    cid, cc_id, lang = _board_params(board)
    query = {"cid": cid, "lang": lang, "locale": lang}
    if cc_id:
        query["ccId"] = cc_id
    return cid, query


# The helpers below read a requisition that has been through drop_nulls.

def _string_field(req, code):
    for f in (req.get("customFieldGroup") or {}).get("stringFields") or []:
        if (f.get("nameCode") or {}).get("codeValue") == code:
            return (f.get("stringValue") or "").strip()
    return ""


def _location(req):
    names = (((loc.get("nameCode") or {}).get("shortName") or "").strip()
             for loc in req.get("requisitionLocations") or [])
    return join_places(" ; ", dict.fromkeys(names))


def fetch_adp(board):
    cid, base_q = _cid_and_query(board)
    company = board.get("name", "")

    reqs, unreadable, skip, declared, limit = [], 0, 1, None, False
    for _ in range(_PAGE_CAP):
        # Built by hand: requests would encode `$top` as `%24top`.
        url = f"{_API}?{urlencode(base_q)}&$top={_PAGE_SIZE}&$skip={skip}"
        r = HTTP.get(url, headers=_HEADERS, timeout=TIMEOUT)
        r.raise_for_status()
        data = r.json()
        received = len(data["jobRequisitions"])
        rows = [req for req in drop_nulls(data)["jobRequisitions"] if isinstance(req, dict)]
        unreadable += received - len(rows)
        reqs.extend(rows)
        # The latest total: postings can be added during the read.
        meta = data.get("meta") or {}
        declared = latest_total(declared, meta.get("totalNumber"), received)
        total = declared_total(declared, received, _PAGE_SIZE)
        skip += received
        if not received or skip > total:
            break
        polite_sleep(0.5)
    else:
        limit = True  # the cap stopped it with pages left

    report_read(board, read=distinct_postings(reqs, "itemID") + unreadable, total=declared,
                unreadable=unreadable, limit=limit)

    jobs = []
    for req in reqs:
        key = _string_field(req, "ExternalJobID") or req.get("itemID")
        link_q = dict(base_q, jobId=key)
        link_q.pop("locale")
        jobs.append(make_job(
            board, f"adp:{cid}", key,
            title=html.unescape(req.get("requisitionTitle") or ""),
            location=_location(req),
            posted=(req.get("postDate") or "")[:10],
            url=f"{_JOB_PAGE}?{urlencode(link_q)}" if not is_blank(key) else "",
            company=company,
        ))
    return jobs


def probe_entry(url, page_html, slug, on_ats):
    """Off-host (a company page embedding an ADP link), pin the embedded board's
    cid/ccId/lang — the company URL itself carries none of them."""
    if on_ats:
        return {}
    m = _EMBED_RE.search(page_html or "")
    if not m:
        return {}
    q = parse_qs(urlparse(html.unescape(m.group(0))).query)
    return {k: q[k][0] for k in ("cid", "ccId", "lang") if q.get(k)}


def describe(job, board):
    """The job's description, from the requisition by key (module docstring). Raises
    when the request fails or finds no requisition, and is "" for a posting with no
    key, which make_job keyed on its title and location instead. That key is matched
    whole: ExternalJobID is free text, so a "|" alone doesn't mark it, and nothing
    changes a job's title or location after make_job."""
    cid, query = _cid_and_query(board)
    key = job["id"].removeprefix(f"adp:{cid}:")
    if key == f"{job['title']}|{job['location']}":
        return ""
    r = HTTP.get(f"{_API}/{quote(key, safe='')}?{urlencode(query)}", headers=_HEADERS,
                 timeout=TIMEOUT)
    r.raise_for_status()
    req = drop_nulls(r.json())
    if is_blank(req.get("itemID")):
        raise LookupError(f"ADP has no requisition {key} for cid {cid}")
    return html_to_text(req.get("requisitionDescription") or "")
