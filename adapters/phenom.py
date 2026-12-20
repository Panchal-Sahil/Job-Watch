"""Phenom People ATS adapter.

Reads the `phApp` config off the board page, then pages its /widgets search API.
It searches by keyword: each term in the board's `"query"` (else the top-level
`query_terms`, which make_fetcher injects) is one search, and results are merged
by the site's own id. With no terms at all it runs one empty search, which
returns every job on the site.
"""

import html
import json
from urllib.parse import urlparse

from adapters.common import BROWSER_UA, HTTP, declared_total, polite_sleep, TIMEOUT
from adapters.record import drop_nulls, is_blank, join_places, make_job

_PAGE_SIZE = 100


def _extract_js_object(text, marker):
    """Pull the first balanced {...} JSON object after `marker`."""
    i = text.find(marker)
    if i < 0:
        return None
    i = text.find("{", i)
    depth = 0
    for j in range(i, len(text)):
        if text[j] == "{":
            depth += 1
        elif text[j] == "}":
            depth -= 1
            if depth == 0:
                return drop_nulls(json.loads(text[i : j + 1]))
    return None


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
    # phApp.widgetApiEndpoint always points to root /widgets.
    base_url = cfg.get("baseUrl")
    if base_url:
        url_path = urlparse(url).path
        base_path = urlparse(base_url).path
        idx = url_path.find(base_path)
        if idx > 0:
            ep = urlparse(endpoint)
            endpoint = ep._replace(path=url_path[:idx] + ep.path).geturl()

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
                on_workday = "myworkdayjobs.com" in ap.netloc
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
                    url=apply.removesuffix("/apply"),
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
