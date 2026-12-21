"""Yello (Recsolu) ATS adapter.

URL pattern: https://<subdomain>.yello.co/job_boards/<board_id>
Search API:  GET /job_boards/<board_id>/search?query=&filters=[]&page_number=N
Returns JSON with an HTML fragment, count_on_page, and more_requisitions flag.
The fragment carries no location at all; only the job's own page names it, as a
<span> after the req-id <span> under the <h1> title (EY Global: "CAN-Waterloo",
or several comma-joined offices). That is one request per job, so only jobs whose
title the advisory `title_ok` says could pass the filters are looked up; the rest
keep a blank location. So does a posting with no req id, which the lookup needs to
tell the two spans apart.

The read is reported (common.report_read), counting postings by their page's slug.
Page 1 declares the job total in words, as display_count_text ("1812 Results"); later
pages send -1 there. A page 1 without a number there leaves the total unknown. The
report also says whether an empty page came back while more_requisitions said more
remain (`stopped_at`), or the page limit (_PAGE_CAP) stopped the read with more left.
A page's count_on_page beyond the postings parsed from its fragment counts as
unreadable.

Rows repeat across pages when the site's ordering shifts mid-read (EY Global,
2026-12: 1812 rows, 1805 distinct, of "1812 Results"), and the postings they push out
never arrive. Counting distinct postings against the total reports that gap.

The job page carries no JobPosting data. `describe` reads its description from the
page's `job-details__description` section; an unknown posting redirects to the board's
listing, which has none.
"""

import re
from html import unescape
from urllib.parse import urlparse

from adapters.common import (HEADERS, HTTP, TIMEOUT, distinct_postings, elements_html,
                             fill_blank_locations, has_class, html_to_text, job_page_html,
                             polite_sleep, report_read)
from adapters.record import drop_nulls, is_blank, make_job

# Pages read at most (25 postings each), so a board that always says more remain
# can't loop forever. EY Global, the biggest seen, had 73.
_PAGE_CAP = 400

# A posting in the fragment: its title link, then its req id and posting date, which are
# only looked for up to the next posting's link.
_LINK_RE = re.compile(r'href="/jobs/([^?"]*)\?job_board_id=[^"]*"[^>]*>(.*?)</a>', re.S)
_REQ_ID_RE = re.compile(r'<div>\s*<span>(\d+)</span>\s*</div>')
_POSTED_RE = re.compile(r'search-results__post-time[^>]*>(.*?)</div>', re.S)

# The spans under the job page's <h1>: the req id, then the location.
_DETAIL_SPANS = re.compile(r'details-top__title.*?</h1>(.*?)</div>', re.S)
_SPAN = re.compile(r"<span[^>]*>([^<]*)</span>")

# The job total leading page 1's display_count_text: "1812 Results", "1,812 Results".
_COUNT_TEXT = re.compile(r"\s*(\d[\d,]*)\b")

_HEADERS = {**HEADERS, "Accept": "application/json"}
# The job page is content-negotiated: a JSON Accept (HEADERS' default) gets `{}`.
_PAGE_HEADERS = {"User-Agent": HEADERS["User-Agent"], "Accept": "text/html"}


def _parse_board_url(url):
    p = urlparse(url)
    origin = f"{p.scheme}://{p.netloc}"
    segs = [s for s in p.path.split("/") if s]
    board_id = segs[-1] if segs else ""
    return origin, board_id


def _postings(fragment):
    """(slug, title, req id, posted) for each posting in a search fragment, the last two
    "" when it has none."""
    links = list(_LINK_RE.finditer(fragment))
    ends = [m.start() for m in links[1:]] + [len(fragment)]
    for link, end in zip(links, ends):
        rest = fragment[link.end():end]
        req_id, posted = _REQ_ID_RE.search(rest), _POSTED_RE.search(rest)
        yield (link.group(1), unescape(link.group(2)),
               req_id.group(1) if req_id else "", posted.group(1) if posted else "")


def _job_total(count_text):
    """The job total in page 1's display_count_text, or None when it holds none (it
    can be missing, or -1 as on later pages)."""
    m = _COUNT_TEXT.match(count_text) if isinstance(count_text, str) else None
    return int(m.group(1).replace(",", "")) if m else None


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

    jobs, with_page, rows = [], [], []
    unreadable, limit, stopped_at, total = 0, False, None, None
    for page in range(1, _PAGE_CAP + 1):
        if page > 1:
            polite_sleep(1)
        resp = HTTP.get(
            search_url,
            params={"query": "", "filters": "[]", "page_number": page},
            headers=_HEADERS,
            timeout=TIMEOUT,
        )
        resp.raise_for_status()
        data = drop_nulls(resp.json())
        if page == 1:
            total = _job_total(data.get("display_count_text"))

        postings = list(_postings(data["html"]))  # no fragment at all fails the board
        rows += [{"slug": slug} for slug, *_ in postings]
        for slug, title, req_id, posted in postings:
            job = make_job(
                board, f"yello:{board_id}", req_id,
                title=title,
                posted=posted,
                url=f"{origin}/jobs/{slug}?job_board_id={board_id}" if slug else "",
                company=company,
            )
            jobs.append(job)
            if slug and req_id:
                with_page.append(job)

        count = data.get("count_on_page")
        if is_blank(count):
            count = len(postings)
        unreadable += max(0, count - len(postings))
        if not data.get("more_requisitions"):
            break
        if count == 0:
            stopped_at = page  # more said to remain, but none came
            break
    else:
        limit = True  # the cap stopped it with more left

    report_read(board, read=distinct_postings(rows, "slug") + unreadable, total=total,
                unreadable=unreadable, limit=limit, stopped_at=stopped_at)
    # These ids end in the req id, which the job page lists before the location.
    fill_blank_locations(board, with_page, lambda job: _job_page_location(
        job["url"], job["id"].rsplit(":", 1)[1]))
    return jobs


def describe(job, board):
    """The job's description: its page's description section as plain text, or "" for
    a page without one. Raises when the page fails."""
    sections = elements_html(job_page_html(job, board),
                             lambda tag, attrs: has_class(attrs, "job-details__description"))
    return html_to_text(sections[0]) if sections else ""
