"""Eightfold (PCSX career site) ATS adapter.

Reads the board page's CSRF token and API domain, then pages /api/pcsx/search.
Like Phenom it searches by keyword: each term in the board's `"query"` (else the
top-level `query_terms`) is one search, merged by position id, and no terms means
one empty search for the whole site. Pin the API domain as `"domain":
"company.com"` when the page doesn't declare it.

The inbox step's description (`describe`) comes from /api/pcsx/position_details,
whose `jobDescription` is HTML; it needs no CSRF token. The job page's JobPosting
data is not used: its description comes flattened and cut short (Microsoft: 3452
characters of text against the API's 10761, 2026-12-20).
"""

import re
from datetime import datetime, timezone
from urllib.parse import urlparse

from adapters.common import (BROWSER_UA, declared_total, html_to_text, HTTP, new_session,
                             TIMEOUT)
from adapters.record import drop_nulls, is_blank, join_places, make_job

# First match is the site's own domain; the cookie block also has a "domain".
_DOMAIN_RE = re.compile(r'(?:&#34;|")domain(?:&#34;|")\s*:\s*(?:&#34;|")([a-z0-9.\-]+\.[a-z]{2,})')
_CSRF_RE = re.compile(r'name="_csrf"\s+content="([^"]+)"')

PAGE = 10  # server caps at 10 regardless of `num`


def fetch_eightfold(board):
    url = board["url"]
    host = urlparse(url).netloc
    ua = {"User-Agent": BROWSER_UA}

    sess = new_session()
    sess.headers.update(ua)
    page = sess.get(url, timeout=TIMEOUT)
    page.raise_for_status()

    m = _CSRF_RE.search(page.text)
    if not m:
        raise RuntimeError("no _csrf token on page (not an Eightfold PCSX site?)")
    csrf = m.group(1)

    domain = board.get("domain")
    if not domain:
        dm = _DOMAIN_RE.search(page.text)
        if not dm:
            raise RuntimeError("could not determine Eightfold API domain")
        domain = dm.group(1)

    company = board.get("name", domain)
    api = f"https://{host}/api/pcsx/search"
    headers = {"User-Agent": BROWSER_UA, "Accept": "application/json",
               "Referer": url, "X-CSRF-Token": csrf}

    terms = board.get("query") or [""]
    if isinstance(terms, str):
        terms = [terms]

    by_id = {}
    for term in terms:
        start, total = 0, None
        while True:
            params = {"domain": domain, "start": start, "num": PAGE,
                      "sort_by": "relevance"}
            if term:
                params["query"] = term
            r = sess.get(api, params=params, headers=headers, timeout=TIMEOUT)
            r.raise_for_status()
            data = r.json()["data"]
            received = len(data["positions"])
            for p in drop_nulls(data)["positions"]:
                pid = p.get("id")
                ts = p.get("postedTs") or p.get("creationTs")
                path = p.get("positionUrl")
                job = make_job(
                    board, f"ef:{domain}", pid,
                    title=p.get("name"),
                    location=join_places("; ", p.get("locations")
                                         or p.get("standardizedLocations") or []),
                    posted=(datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d")
                            if ts else ""),
                    url=f"https://{host}{path}" if not is_blank(path) else "",
                    company=company,
                )
                # Postings with no id would all share one key, so they merge on the job's.
                by_id[job["id"] if is_blank(pid) else pid] = job
            total = declared_total(data.get("count") or total, received, PAGE)
            start += received
            if received < PAGE or start >= total or start > 2000:
                break
    return list(by_id.values())


def describe(job, board):
    """The job's description, from its position details (module docstring). The id is
    `ef:<domain>:<position id>`, with the domain the list fetch used. Raises when the
    endpoint fails."""
    _, domain, position = job["id"].split(":", 2)
    host = urlparse(board["url"]).netloc
    resp = HTTP.get(f"https://{host}/api/pcsx/position_details",
                    params={"position_id": position, "domain": domain},
                    headers={"User-Agent": BROWSER_UA, "Accept": "application/json"},
                    timeout=TIMEOUT)
    resp.raise_for_status()
    details = drop_nulls(resp.json()).get("data") or {}
    return html_to_text(details.get("jobDescription") or "")
