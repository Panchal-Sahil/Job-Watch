"""Lever ATS adapter."""

import time

from adapters.common import HEADERS, HTTP, TIMEOUT, _slug_from_url, pin_slug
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
