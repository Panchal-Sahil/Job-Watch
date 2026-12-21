"""Radancy / TalentBrew career site adapter.

The read is reported (common.report_read), counting postings by job id (or link, for
one without), against the job total page 1 declares (`data-total-job-results`). Not
`data-total-results` beside it: that also counts the site's content pages
(`data-total-content-results`; McKesson, 2026-12: 779 = 714 jobs + 65). A template
without the attribute leaves the total unknown. The report also says which page
stopped the read: a page with no new jobs before the last declared one
(`stopped_at`), or the fixed page limit on a site that declares no count (`limit`).
A job anchor without a job link can't be read, and is reported as unreadable unless
its job was read from another link.

The inbox step's description (`describe`) comes from the job page's schema.org
JobPosting data (Intuit, 2026-12-20).
"""

import html
import re
from urllib.parse import urlparse

from adapters.common import (BROWSER_UA, HTTP, job_page_description, polite_sleep,
                             report_read, TIMEOUT)
from adapters.record import is_blank, make_job

# Page limit for a results page that declares no page count, so a broken page
# can't loop forever. A declared count is followed with no cap on top of it.
FALLBACK_PAGES = 41
# <section id="search-results" ... data-total-pages="146" ...> on page 1.
_TOTAL_PAGES_RE = re.compile(r'\bdata-total-pages="(\d+)"')
# Beside it: data-total-job-results="2237", the job total.
_TOTAL_JOBS_RE = re.compile(r'\bdata-total-job-results="(\d+)"')


def fetch_radancy(board):
    """Radancy / TalentBrew. Server-rendered HTML, paginated with `?p=N`.

    Page 1 declares the board's page count (`data-total-pages`); every page up to
    it is fetched. Without one, paging stops at FALLBACK_PAGES and reports it.
    """
    parsed = urlparse(board["url"])
    host = parsed.netloc
    company = board.get("name", host)
    base = f"https://{host}{parsed.path}"
    query = parsed.query
    ua = {"User-Agent": BROWSER_UA}

    # Three template variants: title from data-title / heading / link text;
    # location from a *location* span inside the <a> or in the block after it.
    anchor_re = re.compile(r'<a\s+([^>]*\bdata-job-id="[^"]*"[^>]*)>(.*?)</a>', re.S)
    title_re = re.compile(r'class="[^"]*title[^"]*"[^>]*>(.*?)</', re.S)
    # Close on any tag: location is <span> in some templates, <li> in others.
    loc_re = re.compile(r'class="[^"]*location[^"]*"[^>]*>(.*?)</', re.S)
    # Fallback for a blank first pass: the whole location element, up to its own
    # closing tag (Munich Re's <li> opens with an empty <i class="icon"></i>).
    loc_el_re = re.compile(r'<(\w+)[^>]*\bclass="[^"]*location[^"]*"[^>]*>(.*?)</\1>', re.S)

    def text_of(fragment):
        return re.sub(r"<[^>]+>|\s+", " ", fragment).strip()

    def attr(tag, name):
        m = re.search(name + r'="([^"]*)"', tag)
        return m.group(1) if m else ""

    def get_page(page):
        sep = "&" if query else ""
        r = HTTP.get(f"{base}?{query}{sep}p={page}", headers=ua, timeout=TIMEOUT)
        r.raise_for_status()
        return r.text

    # Resolve the page count up front, from what page 1 declares.
    page, text = 1, get_page(1)
    declared = _TOTAL_PAGES_RE.search(text)
    last_page = int(declared.group(1)) if declared else FALLBACK_PAGES
    declared_jobs = _TOTAL_JOBS_RE.search(text)
    total = int(declared_jobs.group(1)) if declared_jobs else None
    jobs, seen_keys, unreadable_keys = [], set(), set()
    stopped_at, at_limit = None, False
    while True:
        new = 0
        matches = list(anchor_re.finditer(text))
        for i, m in enumerate(matches):
            tag, body = m.group(1), m.group(2)
            href, jid = attr(tag, "href"), attr(tag, "data-job-id")
            # Some templates link a job twice (Alexion: its title, then "View Role").
            key = href if is_blank(jid) else jid
            if "/job/" not in href:
                unreadable_keys.add(key)
                continue
            if key in seen_keys:
                continue
            seen_keys.add(key)
            new += 1
            tm = title_re.search(body)
            title = (attr(tag, "data-title")
                     or (tm.group(1) if tm else "")
                     or re.sub(r"<[^>]+>", "", body))
            # Location from <a> body or block after it; bounded by next anchor
            # (or 2000 chars) so a missing location can't bleed from a neighbor.
            nxt = (matches[i + 1].start() if i + 1 < len(matches)
                   else min(len(text), m.end() + 2000))
            after = text[m.end():nxt]
            ml = loc_re.search(body) or loc_re.search(after)
            location = text_of(ml.group(1)) if ml else ""
            if not location:
                me = loc_el_re.search(body) or loc_el_re.search(after)
                location = text_of(me.group(2)) if me else ""
            jobs.append(make_job(
                board, f"radancy:{host}", jid,
                title=html.unescape(re.sub(r"\s+", " ", title)),
                location=html.unescape(location),
                url=f"https://{host}{href}",
                company=company,
            ))
        # No fresh items guards against a wrong count or jobs vanishing mid-run.
        if new == 0:
            if declared and page < last_page:
                stopped_at = page
            break
        if page >= last_page:
            at_limit = not declared  # a declared count is the end, not a limit
            break
        page += 1
        polite_sleep(0.3)
        text = get_page(page)

    unreadable = len(unreadable_keys - seen_keys)
    report_read(board, read=len(seen_keys) + unreadable, total=total, unreadable=unreadable,
                limit=at_limit, stopped_at=stopped_at,
                pages=last_page if stopped_at is not None else None)
    return jobs


def describe(job, board):
    """The job's description, from its job page (module docstring)."""
    return job_page_description(job, board)
