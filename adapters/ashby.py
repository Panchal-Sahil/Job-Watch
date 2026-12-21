"""Ashby ATS adapter.

The inbox step's description (`describe`) comes from the job page's schema.org
JobPosting data, which keeps its paragraphs and lists (Cohere, Snowflake,
2026-12-20). The board API sends descriptions too, but only in the whole board's
list, too heavy to fetch again for one job.
"""

from adapters.common import (HEADERS, HTTP, job_page_description, TIMEOUT, _slug_from_url,
                             pin_slug)
from adapters.record import drop_nulls, join_places, make_job

# Config field a white-labelled board pins its real slug in.
SLUG_FIELD = "board"


def fetch_ashby(board):
    """Ashby public job-board API.
    URL like https://jobs.ashbyhq.com/<board>  ->  board."""
    slug = _slug_from_url(board["url"], SLUG_FIELD, board)
    company = board.get("name", slug)
    api = f"https://api.ashbyhq.com/posting-api/job-board/{slug}"
    resp = HTTP.get(api, headers=HEADERS, timeout=TIMEOUT)
    resp.raise_for_status()
    jobs = []
    for p in drop_nulls(resp.json())["jobs"]:
        places = [p.get("location")]
        places += [sl.get("location") for sl in p.get("secondaryLocations") or []]
        jobs.append(make_job(
            board, f"ashby:{slug}", p.get("id"),
            title=p.get("title"),
            location=join_places(" ; ", places),
            posted=(p.get("publishedDate") or p.get("updatedDate") or "")[:10],
            url=p.get("jobUrl"),
            company=company,
        ))
    return jobs


def probe_entry(url, page_html, slug, on_ats):
    return pin_slug(SLUG_FIELD, slug, on_ats)


def describe(job, board):
    """The job's description, from its job page (module docstring)."""
    return job_page_description(job, board)
