"""ZohoRecruit ATS adapter.

ZohoRecruit career pages embed all published jobs as JSON inside a hidden
<input id="jobs"> element. The page is server-rendered (no separate API call
needed), but requires following a session redirect, so we use a fresh session.

URL pattern: https://<org>.zohorecruit.com/jobs/<PageName>
             https://<org>.zohorecruit.ca/jobs/<PageName>

The listing's jobs carry `Job_Description` only on some tenants (Karbon Digital, not
SquareShift, 2026-12). A job's own page always does: it hands its record to its
script as `var jobs = JSON.parse('[...]')`, JSON inside a single-quoted JS string
(`\\x22` for `"`), so `describe` reads that page.
"""

import html
import json
import re

from adapters.common import TIMEOUT, html_to_text, job_page_html, new_session
from adapters.record import drop_nulls, is_blank, join_places, make_job

_JOBS_RE = re.compile(r'value="([^"]*)"[^>]*id="jobs"|id="jobs"[^>]*value="([^"]*)"')
_META_RE = re.compile(r'value="([^"]*)"[^>]*id="meta"|id="meta"[^>]*value="([^"]*)"')
_JOB_RECORDS = re.compile(r"\bvar\s+jobs\s*=\s*JSON\.parse\(\s*'((?:[^'\\]|\\.)*)'\s*\)")
_JS_ESCAPE = re.compile(r"\\(x[0-9a-fA-F]{2}|u[0-9a-fA-F]{4}|.)", re.DOTALL)
_JS_CHARS = {"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f", "v": "\v", "0": "\0",
             "\n": ""}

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


def _js_string(body):
    """The value of a single-quoted JS string literal, given what's between its quotes."""
    def char(m):
        esc = m.group(1)
        return chr(int(esc[1:], 16)) if len(esc) > 1 else _JS_CHARS.get(esc, esc)
    return _JS_ESCAPE.sub(char, body)


def describe(job, board):
    """The job's description: the `Job_Description` of its record on its own page
    (module docstring) as plain text, or "" for a page without the record (an unknown
    job id gets such a page) and, without a request, for a posting with no id, which
    make_job gives the board's URL. Raises when the page fails, or when the record
    isn't JSON."""
    records = _JOB_RECORDS.search(job_page_html(job, board))
    if not records:
        return ""
    job_id = job["id"].removeprefix("zohorecruit:")
    for record in drop_nulls(json.loads(_js_string(records.group(1)))):
        if str(record.get("id")) == job_id:
            return html_to_text(record.get("Job_Description") or "")
    return ""
