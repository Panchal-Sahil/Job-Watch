"""Phenom People ATS adapter.

Reads the `phApp` config off the board page, then pages its /widgets search API.
It searches by keyword: each term in the board's `"query"` (else the top-level
`query_terms`, which make_fetcher injects) is one search, and results are merged
by the site's own id. With no terms at all it runs one empty search, which
returns every job on the site.

A posting's link is its `applyUrl`. One without (BRP's 273 of 273 on 2026-12-21,
`externalApply: false`) links to its own page, `<baseUrl>job/<jobId>` under the board
URL's sub-site prefix, as PwC's campus pages are only found there. With no `baseUrl`
or no `jobId` it keeps the board's URL, the search page. The id never depends on it.

The inbox step's description (`describe`) follows the job's link. A Workday link
(most of them) goes through Workday's own hook, as the Workday page's JobPosting text
is flattened: the link is `<host>/<site>/job/...` and the job id carries the tenant
as its prefix (1398 of 1398 Workday links on 2026-12-20). Any other page is read
once: a Phenom job page's `phApp.ddo` job holds the description as HTML, where its
JobPosting is HTML-escaped twice (BRP, OpenText, Lilly) or empty (Bell, PwC campus).
A page without one is read for its JobPosting (Snowflake's Ashby pages). A posting
with the board's URL gets no description.
"""

import html
import json
from urllib.parse import quote, urlparse

from adapters import workday
from adapters.common import (BROWSER_UA, HTTP, declared_total, html_to_text, job_page_html,
                             ld_description, polite_sleep, TIMEOUT)
from adapters.record import drop_nulls, is_blank, join_places, make_job

_PAGE_SIZE = 100


def _on_workday(host):
    """Whether a job link's host is a Workday board's."""
    return "myworkdayjobs.com" in host


def _extract_js_object(text, marker):
    """The JSON object that starts at the first "{" after `marker`, or None. Parsed as
    JSON, so a brace inside a string (a description's) doesn't end it."""
    i = text.find(marker)
    if i < 0:
        return None
    i = text.find("{", i)
    if i < 0:
        return None
    return drop_nulls(json.JSONDecoder().raw_decode(text, i)[0])


def _job_page(job_base, job_id):
    """The posting's own page under `job_base`, or "" (the board's URL) without one."""
    if not job_base or is_blank(job_id):
        return ""
    return job_base + quote(str(job_id).strip(), safe="")


def fetch_phenom(board):
    url = board["url"]
    host = urlparse(url).netloc
    company = board.get("name", host)
    ua = {"User-Agent": BROWSER_UA}

    page = HTTP.get(url, headers=ua, timeout=TIMEOUT)
    page.raise_for_status()
    cfg = _extract_js_object(page.text, "var phApp") or {}
    endpoint = cfg.get("widgetApiEndpoint") or f"https://{host}/widgets"
    locale = cfg.get("locale") or "en_global"
    country = cfg.get("country") or "global"
    page_id = cfg.get("pageId") or "page1"

    # Some sites serve different job pools under a path prefix (e.g. /campus/).
    # phApp.widgetApiEndpoint always points to root /widgets; job pages sit under the
    # prefix too (module docstring).
    base_url = cfg.get("baseUrl")
    job_base = None
    if base_url:
        url_path = urlparse(url).path
        site_root = urlparse(base_url)
        idx = url_path.find(site_root.path)
        if idx > 0:
            ep = urlparse(endpoint)
            endpoint = ep._replace(path=url_path[:idx] + ep.path).geturl()
            site_root = site_root._replace(path=url_path[:idx] + site_root.path)
        job_base = site_root.geturl().rstrip("/") + "/job/"

    terms = board.get("query") or [""]
    if isinstance(terms, str):
        terms = [terms]

    by_id = {}
    headers = {"User-Agent": BROWSER_UA, "Content-Type": "application/json"}
    for term in terms:
        frm, total = 0, None
        while True:
            payload = {
                "lang": locale, "deviceType": "desktop", "country": country,
                "pageName": "search-results", "ddoKey": "refineSearch",
                "from": frm, "jobs": True, "counts": True,
                "all_fields": ["country", "state", "city", "category"],
                "size": _PAGE_SIZE, "clearAll": False, "jdsource": "facets",
                "pageId": page_id, "siteType": "external", "keywords": term,
                "global": True, "selected_fields": {},
                "sort": {"order": "", "field": ""}, "locationData": {},
            }
            r = HTTP.post(endpoint, headers=headers, json=payload, timeout=TIMEOUT)
            r.raise_for_status()
            rs = r.json()["refineSearch"]
            received = len(rs["data"]["jobs"])
            for p in drop_nulls(rs)["data"]["jobs"]:
                jid = p.get("jobId") or p.get("jobSeqNo")
                apply = p.get("applyUrl") or ""
                # Phenom sites fronting Workday: use Workday ID format for cross-adapter dedup.
                ap = urlparse(apply)
                on_workday = _on_workday(ap.netloc)
                prefix = ap.netloc.split(".")[0] if on_workday else f"phenom:{host}"
                # Multi-location postings carry the primary city in
                # cityStateCountry and every city in multi_location.
                locs = [l for l in p.get("multi_location") or []
                        if isinstance(l, str) and not is_blank(l)]
                job = make_job(
                    board, prefix, jid,
                    title=html.unescape(p.get("title") or ""),
                    location=join_places("; ", locs) if len(locs) > 1 else (
                        p.get("cityStateCountry") or p.get("cityState") or p.get("location")),
                    posted=(p.get("postedDate") or p.get("dateCreated") or "")[:10],
                    url=apply.removesuffix("/apply") or _job_page(job_base, p.get("jobId")),
                    company=company,
                )
                # Postings with no id would all share one key, so they merge on the job's.
                by_id[job["id"] if is_blank(jid) else jid] = job
            total = declared_total(rs.get("totalHits") or total, received, _PAGE_SIZE)
            frm += _PAGE_SIZE
            if not received or frm >= total:
                break
            polite_sleep(0.3)
    return list(by_id.values())


def describe(job, board):
    """The job's description, by where its link goes (module docstring)."""
    link = urlparse(job["url"])
    if _on_workday(link.netloc):
        site = link.path.strip("/").partition("/")[0]
        return workday.describe(job, {"url": f"https://{link.netloc}/{site}"})
    page = job_page_html(job, board)
    return _ddo_description(page) or ld_description(page)


def _ddo_description(page):
    """The description of the job a Phenom job page embeds in `phApp.ddo`, as plain
    text, or "" when the page has none."""
    detail = (_extract_js_object(page, "phApp.ddo") or {}).get("jobDetail") or {}
    description = ((detail.get("data") or {}).get("job") or {}).get("description")
    return html_to_text(description) if isinstance(description, str) else ""
