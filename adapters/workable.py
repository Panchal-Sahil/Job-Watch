"""Workable ATS adapter.

Uses the v1 widget API which returns all jobs in a single response (no paging).
URL pattern: https://apply.workable.com/<slug>
API endpoint: https://apply.workable.com/api/v1/widget/accounts/<slug>
"""

from adapters.common import HEADERS, HTTP, TIMEOUT, _slug_from_url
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
