"""Lever ATS adapter.

The inbox step's description (`describe`) comes from the per-posting API, which sends
the posting in parts: `description`, then `lists` (a heading and its <li> items
each), then `additional`, joined here as Lever's own job page shows them. The job
page's JobPosting data is not used: it joins those parts with a literal "\\n" that
reads as text (Achievers, 2026-12-20).
"""

import html
import time
from urllib.parse import quote

from adapters.common import HEADERS, HTTP, html_to_text, TIMEOUT, _slug_from_url, pin_slug
from adapters.record import drop_nulls, join_places, make_job

# Config field a white-labelled board pins its real slug in.
SLUG_FIELD = "company"


def fetch_lever(board):
    """Lever public postings API.
    URL like https://jobs.lever.co/<company>  ->  company."""
    slug = _slug_from_url(board["url"], SLUG_FIELD, board)
    company = board.get("name", slug)
    api = f"https://api.lever.co/v0/postings/{slug}?mode=json"
    resp = HTTP.get(api, headers=HEADERS, timeout=TIMEOUT)
    resp.raise_for_status()
    jobs = []
    for p in drop_nulls(resp.json()):
        cats = p.get("categories") or {}
        all_locs = cats.get("allLocations") or []
        if len(all_locs) > 1:
            location = join_places(" ; ", all_locs)
        else:
            location = cats.get("location")
        created = p.get("createdAt")
        posted = (
            time.strftime("%Y-%m-%d", time.gmtime(created / 1000)) if created else ""
        )
        jobs.append(make_job(
            board, f"lever:{slug}", p.get("id"),
            title=p.get("text"),
            location=location,
            posted=posted,
            url=p.get("hostedUrl"),
            company=company,
        ))
    return jobs


def probe_entry(url, page_html, slug, on_ats):
    return pin_slug(SLUG_FIELD, slug, on_ats)


def describe(job, board):
    """The job's description, from the per-posting API (module docstring). Raises when
    the API fails."""
    slug = _slug_from_url(board["url"], SLUG_FIELD, board)
    posting_id = job["id"].removeprefix(f"lever:{slug}:")
    api = f"https://api.lever.co/v0/postings/{slug}/{quote(posting_id, safe='')}?mode=json"
    resp = HTTP.get(api, headers=HEADERS, timeout=TIMEOUT)
    resp.raise_for_status()
    posting = drop_nulls(resp.json())
    parts = [posting.get("description") or ""]
    for section in posting.get("lists") or []:
        parts.append(f"<h3>{html.escape(section.get('text') or '')}</h3>"
                     f"<ul>{section.get('content') or ''}</ul>")
    parts.append(posting.get("additional") or "")
    return html_to_text("".join(parts))
