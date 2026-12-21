"""Greenhouse ATS adapter.

The plain board list (`/v1/boards/<token>/jobs`) names each job's location in
`location.name`, which some postings leave null (Later). Those jobs' offices are
only in the per-job detail (`/v1/boards/<token>/jobs/<id>`, or the much heavier
list with `?content=true`), so the detail is fetched for blank-location jobs whose
title the advisory `title_ok` says could pass the filters; their `offices[].name`
values are joined with "; ". A failed detail leaves the location blank, and a posting
with no id has no detail to ask for.

The inbox step's description (`describe`) comes from that same detail: its `content`
is the description's HTML escaped once more (Cresta, 2026-12-20), so it is unescaped
before it becomes text. The job page won't do: a sampled custom-domain page had no
JobPosting data.
"""

import html

from adapters.common import (HEADERS, HTTP, html_to_text, TIMEOUT, _slug_from_url,
                             fill_blank_locations, pin_slug)
from adapters.record import drop_nulls, is_blank, join_places, make_job

# Config field a white-labelled board pins its real slug in.
SLUG_FIELD = "token"


def _offices_location(api, job_id):
    """The job detail's offices, joined with "; ". A failed fetch just leaves it
    blank rather than sinking the board."""
    try:
        r = HTTP.get(f"{api}/{job_id}", headers=HEADERS, timeout=TIMEOUT)
    except OSError:  # requests.RequestException is an OSError
        return ""
    if not r.ok:
        return ""
    try:
        detail = drop_nulls(r.json())
    except ValueError:
        return ""
    if not isinstance(detail, dict):
        return ""
    return join_places("; ", (o.get("name") for o in detail.get("offices") or []))


def _api(token):
    """The board's jobs endpoint; a job's detail is `<this>/<id>`."""
    return f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs"


def fetch_greenhouse(board):
    """Greenhouse public board API.
    URL like https://job-boards.greenhouse.io/<token>  ->  token."""
    token = _slug_from_url(board["url"], SLUG_FIELD, board)
    company = board.get("name", token)
    api = _api(token)
    resp = HTTP.get(api, headers=HEADERS, timeout=TIMEOUT)
    resp.raise_for_status()
    jobs, with_id = [], []
    for p in drop_nulls(resp.json())["jobs"]:
        job = make_job(
            board, f"gh:{token}", p.get("id"),
            title=p.get("title"),
            location=(p.get("location") or {}).get("name"),
            posted=(p.get("updated_at") or "")[:10],
            url=p.get("absolute_url"),
            company=company,
        )
        jobs.append(job)
        if not is_blank(p.get("id")):
            with_id.append(job)
    # These ids end in the posting's own id, which names its detail endpoint.
    fill_blank_locations(board, with_id,
                         lambda job: _offices_location(api, job["id"].rsplit(":", 1)[1]))
    return jobs


def probe_entry(url, page_html, slug, on_ats):
    return pin_slug(SLUG_FIELD, slug, on_ats)


def describe(job, board):
    """The job's description, from the per-job API (module docstring). Raises when the
    API fails, and is "" for a posting with no id, which make_job keyed on its title
    and location instead (the "|" between them is never in Greenhouse's integer ids)."""
    token = _slug_from_url(board["url"], SLUG_FIELD, board)
    job_id = job["id"].removeprefix(f"gh:{token}:")
    if "|" in job_id:
        return ""
    resp = HTTP.get(f"{_api(token)}/{job_id}", headers=HEADERS, timeout=TIMEOUT)
    resp.raise_for_status()
    detail = drop_nulls(resp.json())
    return html_to_text(html.unescape(detail.get("content") or ""))
