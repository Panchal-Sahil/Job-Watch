"""RippleMatch public job-board adapter. The `company` filter is the company's
display name, not the URL slug; without it the API returns millions of rows.

The filter is a name search, so it can leak other companies' postings; those are
dropped. But if the API ignores the filter, page 1 comes back full of other companies
with more pages to come. When most of page 1's postings are other companies' and
`has_next` is set, the adapter refuses the board, naming the filter. (A display name
the API doesn't know returns no rows, not the whole board.)

The read is reported (common.report_read), counting postings by `id` before those of
other companies are dropped (dropping them is no gap). A row that isn't a posting
object counts as received but unreadable. Since 2026-12 the API no longer sends
`total_items`, so `PAGE_CAP` stopping the read with `has_next` still set is usually
the only sign of a short board; a total is still compared when one comes.
"""

import html
import re
from urllib.parse import urlparse

from adapters.common import (BROWSER_UA, HTTP, TIMEOUT, distinct_postings, latest_total,
                             name_from_slug, report_read)
from adapters.record import drop_nulls, join_places, make_job

API = "https://app.ripplematch.com/api/public/jobs/unified"

PAGE_CAP = 50


def _same_company(posting, want):
    # Server filter is a name search: substring can leak other companies.
    cn = (posting.get("companyName") or "").strip().lower()
    return want in cn or cn in want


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

        postings = [p for p in data["jobs"] if isinstance(p, dict)]
        others = sum(not _same_company(p, want) for p in postings)
        if page == 1 and pag.get("has_next") and others * 2 > len(postings):
            raise ValueError(
                f"ripplematch company filter '{company}' isn't narrowing: {others} of "
                f"page 1's {len(postings)} postings are other companies' and more pages "
                "follow (refusing to page the whole board)")

        unreadable += received - len(postings)
        rows += postings
        for p in postings:
            if not _same_company(p, want):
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
