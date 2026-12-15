"""Greenhouse ATS adapter.

The plain board list (`/v1/boards/<token>/jobs`) names each job's location in
`location.name`, which some postings leave null (Later). Those jobs' offices are
only in the per-job detail (`/v1/boards/<token>/jobs/<id>`, or the much heavier
list with `?content=true`), so the detail is fetched for blank-location jobs whose
title the advisory `title_ok` says could pass the filters; their `offices[].name`
values are joined with "; ". A failed detail leaves the location blank.
"""

from adapters.common import (HEADERS, HTTP, TIMEOUT, _slug_from_url, fill_blank_locations,
                             pin_slug)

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
        detail = r.json()
    except ValueError:
        return ""
    if not isinstance(detail, dict):
        return ""
    names = ((o or {}).get("name") or "" for o in (detail.get("offices") or []))
    return "; ".join(n.strip() for n in names if n.strip())


def fetch_greenhouse(board):
    """Greenhouse public board API.
    URL like https://job-boards.greenhouse.io/<token>  ->  token."""
    token = _slug_from_url(board["url"], SLUG_FIELD, board)
    company = board.get("name", token)
    api = f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs"
    resp = HTTP.get(api, headers=HEADERS, timeout=TIMEOUT)
    resp.raise_for_status()
    jobs = [
        {
            "id": f"gh:{token}:{p.get('id')}",
            "title": (p.get("title") or "").strip(),
            "location": ((p.get("location") or {}).get("name") or "").strip(),
            "posted": (p.get("updated_at") or "")[:10],
            "url": p.get("absolute_url", board["url"]),
            "company": company,
        }
        for p in resp.json().get("jobs", [])
    ]
    # The id ends in the posting's own id, which names its detail endpoint.
    fill_blank_locations(board, jobs,
                         lambda job: _offices_location(api, job["id"].rsplit(":", 1)[1]))
    return jobs


def probe_entry(url, page_html, slug, on_ats):
    return pin_slug(SLUG_FIELD, slug, on_ats)
