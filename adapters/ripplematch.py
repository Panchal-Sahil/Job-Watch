"""RippleMatch public job-board adapter. The `company` filter is the company's
display name, not the URL slug; without it the API returns millions of rows.

The read is reported (common.report_read), counting postings by `id` before those of
other companies are dropped (the name search leaks them; dropping them is no gap). A
row that isn't a posting object counts as received but unreadable. Since 2026-12 the
API no longer sends `total_items`, so `PAGE_CAP` stopping the read with `has_next`
still set is usually the only sign of a short board; a total is still compared, and
still guarded by `MAX_TOTAL`, when one comes.
"""

import html
import re
from urllib.parse import urlparse

from adapters.common import (BROWSER_UA, HTTP, TIMEOUT, distinct_postings, latest_total,
                             name_from_slug, report_read)
from adapters.record import drop_nulls, join_places, make_job

API = "https://app.ripplematch.com/api/public/jobs/unified"

# Without the company filter the API returns ~2.2M rows. Anything above this
# means the filter silently stopped working.
MAX_TOTAL = 5000
PAGE_CAP = 50


def fetch_ripplematch(board):
    company = board.get("company") or board.get("name")
    if not company:
        raise ValueError(
            "ripplematch board needs a 'company' (the exact RippleMatch display "
            "name) — without it the API returns every company's jobs")
    want = company.strip().lower()
    headers = {"User-Agent": BROWSER_UA, "Accept": "application/json"}

    jobs, rows, unreadable, page, declared, limit = [], [], 0, 1, None, False
    while page <= PAGE_CAP:
        r = HTTP.get(API, params={"company": company, "page": page},
                         headers=headers, timeout=TIMEOUT)
        r.raise_for_status()
        sent = r.json()
        received = len(sent["jobs"])
        data = drop_nulls(sent)
        pag = data.get("pagination") or {}
        declared = latest_total(declared, pag.get("total_items"), received)

        total = pag.get("total_items") or 0
        if total > MAX_TOTAL:
            raise ValueError(
                f"ripplematch company filter '{company}' matched {total} jobs — "
                "the filter isn't narrowing (refusing to page the whole board)")

        postings = [p for p in data["jobs"] if isinstance(p, dict)]
        unreadable += received - len(postings)
        rows += postings
        for p in postings:
            # Server filter is a name search — substring can leak other companies.
            cn = (p.get("companyName") or "").strip().lower()
            if want not in cn and cn not in want:
                continue
            jobs.append(make_job(
                board, "ripplematch", p.get("id"),
                title=html.unescape(p.get("roleName") or ""),
                location=join_places("; ", p.get("locations") or []),
                posted=(p.get("postedDate") or "")[:10],
                url=p.get("applyUrl"),
                company=p.get("companyName") or company,
            ))

        if not pag.get("has_next"):
            break
        page += 1
    else:
        limit = True  # the cap stopped it with pages left

    report_read(board, read=distinct_postings(rows, "id") + unreadable, total=declared,
                unreadable=unreadable, limit=limit)
    return jobs


def probe_entry(url, page_html, slug, on_ats):
    """Pin the exact display name the jobs API filters by, from the page title
    (falling back to the titleized path slug) — as both name and company."""
    name = None
    for pat in (r'og:title"\s+content="[^"]*?[-–]\s*(.+?)\s*\|\s*RippleMatch',
                r'<title[^>]*>[^<]*?[-–]\s*(.+?)\s*\|\s*RippleMatch'):
        m = re.search(pat, page_html, re.I)
        if m:
            name = html.unescape(m.group(1)).strip()
            break
    if not name:
        segs = [s for s in urlparse(url).path.split("/") if s]
        name = name_from_slug(segs[-1]) if segs else None
    return {"name": name, "company": name} if name else {}
