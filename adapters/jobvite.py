"""Jobvite ATS adapter (HTML-scraped).

Jobvite hosts company boards at jobs.jobvite.com/<slug>. There is no public
JSON API; jobs are server-rendered into HTML tables. All postings appear on a
single page (no pagination). No posted-date is exposed in the listing HTML.

`describe` reads a job's description from its page's `jv-job-detail-description` div,
which every tenant's job page has; only some add a schema.org JobPosting.
"""

import re
from html import unescape
from urllib.parse import urlparse

from adapters.common import (BROWSER_UA, elements_html, has_class, html_to_text, HTTP,
                             job_page_html, name_from_slug, TIMEOUT)
from adapters.record import is_blank, make_job


# The title stops at its own </a> and the location cell is optional, so a posting
# without one can't run on into the next posting.
_ROW = re.compile(
    r'<td\s+class="jv-job-list-name">\s*'
    r'<a\s+href="(/[^"]+/job/([^"]*))">((?:(?!</a>).)*)</a>\s*'
    r'</td>'
    r'(?:\s*<td\s+class="jv-job-list-location">(.*?)</td>)?',
    re.DOTALL,
)


def _text(fragment):
    return unescape(re.sub(r"\s+", " ", fragment or ""))


def fetch_jobvite(board):
    """Jobvite public board at jobs.jobvite.com/<slug> (HTML-scraped)."""
    url = board["url"]
    parsed = urlparse(url)
    host = parsed.netloc
    segs = [s for s in parsed.path.split("/") if s]
    slug = board.get("board") or (segs[0] if segs else host.split(".")[0])
    company = board.get("name", slug)

    page_url = f"https://{host}/{slug}"
    r = HTTP.get(page_url, headers={"User-Agent": BROWSER_UA}, timeout=TIMEOUT)
    r.raise_for_status()

    jobs = []
    for m in _ROW.finditer(r.text):
        href, job_id, title_raw, loc_raw = m.groups()
        jobs.append(make_job(
            board, f"jobvite:{slug}", job_id,
            title=_text(title_raw),
            location=_text(loc_raw),
            url=f"https://{host}{href}" if not is_blank(job_id) else "",
            company=company,
        ))
    return jobs


def describe(job, board):
    """The job's description: its page's description div as plain text, or "" for a
    page without one (an unknown posting redirects to the listing). Raises when the
    page fails."""
    found = elements_html(job_page_html(job, board),
                          lambda tag, attrs: has_class(attrs, "jv-job-detail-description"))
    return html_to_text(found[0]) if found else ""


def probe_entry(url, page_html, slug, on_ats):
    """On jobs.jobvite.com the first path segment is the company."""
    segs = [s for s in urlparse(url).path.split("/") if s]
    return {"name": name_from_slug(segs[0])} if on_ats and segs else {}
