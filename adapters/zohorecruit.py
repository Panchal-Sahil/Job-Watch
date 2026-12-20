"""ZohoRecruit ATS adapter.

ZohoRecruit career pages embed all published jobs as JSON inside a hidden
<input id="jobs"> element. The page is server-rendered (no separate API call
needed), but requires following a session redirect, so we use a fresh session.

URL pattern: https://<org>.zohorecruit.com/jobs/<PageName>
             https://<org>.zohorecruit.ca/jobs/<PageName>
"""

import html
import json
import re

from adapters.common import TIMEOUT, new_session
from adapters.record import drop_nulls, is_blank, join_places, make_job

_JOBS_RE = re.compile(r'value="([^"]*)"[^>]*id="jobs"|id="jobs"[^>]*value="([^"]*)"')
_META_RE = re.compile(r'value="([^"]*)"[^>]*id="meta"|id="meta"[^>]*value="([^"]*)"')

_HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) jobwatch/1.0",
    "Accept": "text/html",
}


def _title_slug(title):
    return re.sub(r'["\~`!@#$%^&*()\=+\[\]{}|:;<>\\/,.?\'\s]+', "-", title)


def fetch_zohorecruit(board):
    url = board["url"]
    sess = new_session()
    resp = sess.get(url, headers=_HEADERS, timeout=TIMEOUT, allow_redirects=True)
    resp.raise_for_status()
    page = resp.text

    m = _JOBS_RE.search(page)
    if not m:
        return []
    raw_jobs = drop_nulls(json.loads(html.unescape(m.group(1) or m.group(2))))

    company = board.get("name", "")
    if not company:
        mm = _META_RE.search(page)
        if mm:
            blob = html.unescape(mm.group(1) or mm.group(2) or "{}")
            meta = drop_nulls(json.loads(blob)) or {}
            org = meta.get("org_info") or {}
            company = org.get("company_name")
        if not company:
            company = url.split("/")[2].split(".")[0]

    base_url = url.rstrip("/")
    jobs = []
    for p in raw_jobs:
        jid = p.get("id")
        title = (p.get("Posting_Title") or p.get("Job_Opening_Name") or "").strip()
        slug = _title_slug(title) if title else jid
        jobs.append(make_job(
            board, "zohorecruit", jid,
            title=title,
            location=join_places(", ", (p.get("City"), p.get("State"), p.get("Country"))),
            posted=(p.get("Date_Opened") or "")[:10],
            url=f"{base_url}/{jid}/{slug}" if not is_blank(jid) else "",
            company=company,
        ))
    return jobs
