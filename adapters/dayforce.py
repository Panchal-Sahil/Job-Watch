"""Dayforce (Ceridian) ATS adapter. Requires a CSRF token:
GET landing page (cookies) -> GET /api/auth/csrf -> POST search with X-CSRF-TOKEN.

The read is reported (common.report_read) against the latest `maxCount` from a page
with postings. Postings are counted by their `jobPostingId`; a row that isn't a
posting object counts as received but unreadable.

The job page carries no JobPosting data. `describe` reads the posting from the page's
__NEXT_DATA__ JSON (props.pageProps.jobData), its description in three parts under
jobPostingContent: header, description, footer. An unknown posting answers 404.
"""

import json
import re
from urllib.parse import urlparse

from adapters.common import (BROWSER_UA, TIMEOUT, declared_total, distinct_postings,
                             job_page_html, latest_total, name_from_slug, new_session,
                             report_read, sections_text)
from adapters.record import drop_nulls, is_blank, join_places, make_job

PAGE_SIZE = 25


def _location(loc):
    """'City, State', or the full address for a place listed without either."""
    return (join_places(", ", (loc.get("cityName"), loc.get("stateCode")))
            or loc.get("formattedAddress"))


def fetch_dayforce(board):
    parsed = urlparse(board["url"])
    host = parsed.netloc
    segs = [s for s in parsed.path.split("/") if s]

    locale = board.get("locale")
    if not locale and segs and re.fullmatch(r"[a-z]{2}-[A-Z]{2}", segs[0]):
        locale = segs[0]
        segs = segs[1:]
    locale = locale or "en-US"

    namespace = board.get("namespace") or (segs[0] if segs else None)
    job_board_code = board.get("board") or (segs[1] if len(segs) >= 2 else None)
    if not namespace or not job_board_code:
        raise ValueError(f"Could not parse Dayforce namespace/board from URL: {board['url']}")
    company = board.get("name", namespace)

    sess = new_session()
    sess.headers["User-Agent"] = BROWSER_UA
    board_page = f"https://{host}/{locale}/{namespace}/{job_board_code}"

    sess.get(board_page, timeout=TIMEOUT).raise_for_status()  # prime cookies
    csrf = sess.get(f"https://{host}/api/auth/csrf", timeout=TIMEOUT)
    csrf.raise_for_status()
    token = drop_nulls(csrf.json()).get("csrfToken") or ""

    api = f"https://{host}/api/geo/{namespace}/jobposting/search"
    headers = {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "Origin": f"https://{host}",
        "Referer": board_page,
        "X-CSRF-TOKEN": token,
    }

    jobs, rows, unreadable, start, declared = [], [], 0, 0, None
    while True:
        body = {
            "clientNamespace": namespace,
            "jobBoardCode": job_board_code,
            "cultureCode": locale,
            "searchText": "",
            "distanceUnit": 0 if locale.lower().startswith("fr") else 1,
            "paginationStart": start,
        }
        r = sess.post(api, headers=headers, json=body, timeout=TIMEOUT)
        r.raise_for_status()
        data = r.json()
        received = len(data["jobPostings"])
        postings = [p for p in drop_nulls(data)["jobPostings"] if isinstance(p, dict)]
        unreadable += received - len(postings)
        rows += postings
        for p in postings:
            jid = p.get("jobPostingId")
            jobs.append(make_job(
                board, f"dayforce:{namespace}", jid,
                title=p.get("jobTitle"),
                location=join_places("; ", map(_location, p.get("postingLocations") or [])),
                posted=(p.get("postingStartTimestampUTC") or "")[:10],
                url=f"{board_page}/jobs/{jid}" if not is_blank(jid) else "",
                company=company,
            ))
        start = (data.get("offset") or start) + (data.get("count") or received)
        declared = latest_total(declared, data.get("maxCount"), received)
        total = declared_total(declared, received, PAGE_SIZE)
        if not received or start >= total:
            break

    report_read(board, read=distinct_postings(rows, "jobPostingId") + unreadable,
                total=declared, unreadable=unreadable)
    return jobs


_NEXT_DATA = re.compile(r'<script[^>]*\bid="__NEXT_DATA__"[^>]*>(.*?)</script\s*>', re.S)
_CONTENT_PARTS = ("jobDescriptionHeader", "jobDescription", "jobDescriptionFooter")


def describe(job, board):
    """The job's description from its page's __NEXT_DATA__ (module docstring): its parts
    as plain text, or "" for a page without them. Raises when the page fails, or when
    its __NEXT_DATA__ isn't JSON."""
    script = _NEXT_DATA.search(job_page_html(job, board))
    if not script:
        return ""
    data = drop_nulls(json.loads(script.group(1)))
    job_data = ((data.get("props") or {}).get("pageProps") or {}).get("jobData") or {}
    content = job_data.get("jobPostingContent") or {}
    return sections_text(("", content.get(part) or "") for part in _CONTENT_PARTS)


def probe_entry(url, page_html, slug, on_ats):
    """On jobs.dayforcehcm.com the namespace (first segment after the locale) names the company."""
    segs = [s for s in urlparse(url).path.split("/") if s]
    if segs and re.fullmatch(r"[a-z]{2}-[A-Z]{2}", segs[0]):
        segs = segs[1:]
    return {"name": name_from_slug(segs[0])} if on_ats and segs else {}
