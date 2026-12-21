"""JazzHR ATS adapter (HTML-scraped).

JazzHR hosts company job boards at <tenant>.applytojob.com/apply.
There is no public JSON API; jobs come from the listing HTML table.

Row IDs encode the posting timestamp: row_job_YYYYMMDDHHMMSS_<internalid>.
The short alphanumeric job slug (e.g. hKQA66W5Ad) from the detail URL is
used as the stable dedup key. The patterns also match a field left empty, so a
posting with no slug or timestamp is still read.

The inbox step's description (`describe`) comes from the job page's schema.org
JobPosting data (Rodan Energy Solutions, 2026-12-20).
"""

import re
from html import unescape
from urllib.parse import urlparse

from adapters.common import BROWSER_UA, HTTP, job_page_description, TIMEOUT
from adapters.record import make_job


_ROW = re.compile(
    r'<tr\s+id="row_job_(\d{14}|)_[^"]*"[^>]*>(.*?)</tr>', re.DOTALL
)
_LINK = re.compile(
    r'<a\s+class="job_title_link"\s+href="/apply/jobs/details/(\w*)[^"]*">([^<]*)</a>'
)
_LOC = re.compile(r'</td>\s*<td[^>]*>\s*(.*?)\s*</td>', re.DOTALL)


def fetch_jazzhr(board):
    """JazzHR public board at <tenant>.applytojob.com/apply (HTML-scraped)."""
    parsed = urlparse(board["url"])
    tenant = parsed.netloc.split(".")[0]
    host = parsed.netloc
    company = board.get("name", tenant)

    r = HTTP.get(
        f"https://{host}/apply/jobs",
        headers={"User-Agent": BROWSER_UA},
        timeout=TIMEOUT,
    )
    r.raise_for_status()

    jobs = []
    for m in _ROW.finditer(r.text):
        ts, body = m.group(1), m.group(2)
        lm = _LINK.search(body)
        loc_m = _LOC.search(body)
        if not lm:
            continue
        slug = lm.group(1)
        jobs.append(make_job(
            board, f"jazzhr:{tenant}", slug,
            title=unescape(lm.group(2)),
            location=unescape(loc_m.group(1)) if loc_m else "",
            posted=f"{ts[:4]}-{ts[4:6]}-{ts[6:8]}" if ts else "",
            url=f"https://{host}/apply/jobs/details/{slug}" if slug else "",
            company=company,
        ))
    return jobs


def describe(job, board):
    """The job's description, from its job page (module docstring)."""
    return job_page_description(job, board)
