"""Yello (Recsolu) ATS adapter.

URL pattern: https://<subdomain>.yello.co/job_boards/<board_id>
Search API:  GET /job_boards/<board_id>/search?query=&filters=[]&page_number=N
Returns JSON with an HTML fragment, count_on_page, and more_requisitions flag.
The fragment carries no location at all; only the job's own page names it, as a
<span> after the req-id <span> under the <h1> title (EY Global: "CAN-Waterloo",
or several comma-joined offices). That is one request per job, so only jobs whose
title the advisory `title_ok` says could pass the filters are looked up; the rest
keep a blank location.
"""

import re
from html import unescape
from urllib.parse import urlparse

from adapters.common import HEADERS, HTTP, TIMEOUT, polite_sleep

_JOB_RE = re.compile(
    r'href="/jobs/([^?"]+)\?job_board_id=[^"]*"[^>]*>'
    r'(.*?)</a>.*?'
    r'<div>\s*<span>(\d+)</span>\s*</div>.*?'
    r'search-results__post-time[^>]*>(.*?)</div>',
    re.S,
)

# The spans under the job page's <h1>: the req id, then the location.
_DETAIL_SPANS = re.compile(r'details-top__title.*?</h1>(.*?)</div>', re.S)
_SPAN = re.compile(r"<span[^>]*>([^<]*)</span>")

_HEADERS = {**HEADERS, "Accept": "application/json"}
# The job page is content-negotiated: a JSON Accept (HEADERS' default) gets `{}`.
_PAGE_HEADERS = {"User-Agent": HEADERS["User-Agent"], "Accept": "text/html"}


def _parse_board_url(url):
    p = urlparse(url)
    origin = f"{p.scheme}://{p.netloc}"
    segs = [s for s in p.path.split("/") if s]
    board_id = segs[-1] if segs else ""
    return origin, board_id


def _job_page_location(url, req_id):
    """Location from the job's own page. A failed fetch just leaves it blank
    rather than sinking the board."""
    try:
        r = HTTP.get(url, headers=_PAGE_HEADERS, timeout=TIMEOUT)
    except OSError:  # requests.RequestException is an OSError
        return ""
    if not r.ok:
        return ""
    m = _DETAIL_SPANS.search(r.text)
    if not m:
        return ""
    for span in _SPAN.findall(m.group(1)):
        text = unescape(span).strip()
        if text and text != req_id:
            return text
    return ""


def fetch_yello(board):
    origin, board_id = _parse_board_url(board["url"])
    company = board.get("name", board_id)
    search_url = f"{origin}/job_boards/{board_id}/search"

    found = []  # (job, req_id): the detail page lists the req id before the location
    page = 1
    while True:
        resp = HTTP.get(
            search_url,
            params={"query": "", "filters": "[]", "page_number": page},
            headers=_HEADERS,
            timeout=TIMEOUT,
        )
        resp.raise_for_status()
        data = resp.json()

        for slug, raw_title, req_id, posted in _JOB_RE.findall(data.get("html", "")):
            title = unescape(raw_title).strip()
            found.append(({
                "id": f"yello:{board_id}:{req_id}",
                "title": title,
                "location": "",
                "posted": posted.strip(),
                "url": f"{origin}/jobs/{slug}?job_board_id={board_id}",
                "company": company,
            }, req_id))

        if not data.get("more_requisitions") or data.get("count_on_page", 0) == 0:
            break
        page += 1
        polite_sleep(1)

    # One request per job, so ask the advisory title_ok hint first.
    title_ok = board.get("title_ok") or (lambda _t: True)
    for job, req_id in found:
        if not job["location"] and title_ok(job["title"]):
            job["location"] = _job_page_location(job["url"], req_id)
            polite_sleep(0.5)
    return [job for job, _ in found]
