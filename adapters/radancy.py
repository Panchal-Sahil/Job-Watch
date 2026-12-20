"""Radancy / TalentBrew career site adapter."""

import html
import logging
import re
from urllib.parse import urlparse

from adapters.common import BROWSER_UA, HTTP, polite_sleep, TIMEOUT
from adapters.record import is_blank, make_job

log = logging.getLogger(__name__)

# Page limit for a results page that declares no page count, so a broken page
# can't loop forever. A declared count is followed with no cap on top of it.
FALLBACK_PAGES = 41
# <section id="search-results" ... data-total-pages="146" ...> on page 1.
_TOTAL_PAGES_RE = re.compile(r'\bdata-total-pages="(\d+)"')


def fetch_radancy(board):
    """Radancy / TalentBrew. Server-rendered HTML, paginated with `?p=N`.

    Page 1 declares the board's page count (`data-total-pages`); every page up to
    it is fetched. Without one, paging stops at FALLBACK_PAGES and says so.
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
    limit = int(declared.group(1)) if declared else FALLBACK_PAGES
    jobs, seen_keys = [], set()
    while True:
        new = 0
        matches = list(anchor_re.finditer(text))
        for i, m in enumerate(matches):
            tag, body = m.group(1), m.group(2)
            href, jid = attr(tag, "href"), attr(tag, "data-job-id")
            # Some templates link a job twice (Alexion: its title, then "View Role").
            key = href if is_blank(jid) else jid
            if "/job/" not in href or key in seen_keys:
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
            break
        if page >= limit:
            if not declared:
                log.warning("radancy %s: no declared page count; stopped at the "
                            "%d-page limit, later jobs may be missing",
                            company, FALLBACK_PAGES)
            break
        page += 1
        polite_sleep(0.3)
        text = get_page(page)
    return jobs
