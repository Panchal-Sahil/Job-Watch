"""Workable ATS adapter.

Uses the v1 widget API which returns all jobs in a single response (no paging).
URL pattern: https://apply.workable.com/<slug>
API endpoint: https://apply.workable.com/api/v1/widget/accounts/<slug>

The inbox step's description (`describe`) comes from the v2 per-job endpoint,
`/api/v2/accounts/<slug>/jobs/<shortcode>`, whose `description`, `requirements` and
`benefits` are HTML, joined under headings named for the last two. DataVisor filled
all three; Nuvei sent the last two as "" (2026-12-20). A posting that is gone answers
404.
"""

from adapters.common import HEADERS, HTTP, TIMEOUT, _slug_from_url, sections_text
from adapters.record import drop_nulls, join_places, make_job


def fetch_workable(board):
    slug = _slug_from_url(board["url"], "slug", board)
    api = f"https://apply.workable.com/api/v1/widget/accounts/{slug}"
    resp = HTTP.get(api, headers=HEADERS, timeout=TIMEOUT)
    resp.raise_for_status()
    data = drop_nulls(resp.json())
    company = board.get("name") or data.get("name") or slug
    jobs = []
    for p in data["jobs"]:
        jobs.append(make_job(
            board, f"workable:{slug}", p.get("shortcode"),
            title=p.get("title"),
            location=join_places(", ", (p.get("city"), p.get("state"), p.get("country"))),
            posted=(p.get("published_on") or "")[:10],
            url=p.get("url") or p.get("shortlink"),
            company=company,
        ))
    return jobs


def describe(job, board):
    """The job's description, from the per-job endpoint (module docstring). Raises when
    the request fails, and is "" for a posting with no shortcode, which make_job keyed
    on its title and location instead (the "|" between them is never in a shortcode)."""
    slug = _slug_from_url(board["url"], "slug", board)
    shortcode = job["id"].removeprefix(f"workable:{slug}:")
    if "|" in shortcode:
        return ""
    api = f"https://apply.workable.com/api/v2/accounts/{slug}/jobs/{shortcode}"
    resp = HTTP.get(api, headers=HEADERS, timeout=TIMEOUT)
    resp.raise_for_status()
    detail = drop_nulls(resp.json())
    return sections_text([("", detail.get("description") or ""),
                          ("Requirements", detail.get("requirements") or ""),
                          ("Benefits", detail.get("benefits") or "")])
