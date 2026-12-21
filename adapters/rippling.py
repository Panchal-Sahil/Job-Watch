"""Rippling ATS adapter.

The inbox step's description (`describe`) comes from the job by uuid,
`/board/<slug>/jobs/<uuid>`, whose `description` holds two HTML parts, `company` and
`role`, read in that order; its `jsonLd` was null (PacketLabs and PureFacts,
2026-12-20). A posting that is gone answers 404.
"""

from urllib.parse import urlparse

from adapters.common import BROWSER_UA, HTTP, TIMEOUT, sections_text
from adapters.record import drop_nulls, make_job

_HEADERS = {"User-Agent": BROWSER_UA, "Accept": "application/json"}


def _slug(board):
    """The board slug: pinned as `"board"`, else the URL's first path segment."""
    segs = [s for s in urlparse(board["url"]).path.split("/") if s]
    return board.get("board") or (segs[0] if segs else None)


def _api(slug):
    """The board's jobs endpoint; a job is `<this>/<uuid>`."""
    return f"https://api.rippling.com/platform/api/ats/v1/board/{slug}/jobs"


def fetch_rippling(board):
    """Rippling ATS public board API.
    URL like https://ats.rippling.com/<slug>/jobs -> slug."""
    slug = _slug(board)
    company = board.get("name", slug)
    r = HTTP.get(_api(slug), headers=_HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    jobs = []
    for p in drop_nulls(r.json()):
        jobs.append(make_job(
            board, f"rippling:{slug}", p.get("uuid"),
            title=p.get("name"),
            location=(p.get("workLocation") or {}).get("label"),
            url=p.get("url"),
            company=company,
        ))
    return jobs


def describe(job, board):
    """The job's description, from the job by uuid (module docstring). Raises when the
    request fails, and is "" for a posting with no uuid, which make_job keyed on its
    title and location instead (the "|" between them is never in a uuid)."""
    slug = _slug(board)
    uuid = job["id"].removeprefix(f"rippling:{slug}:")
    if "|" in uuid:
        return ""
    r = HTTP.get(f"{_api(slug)}/{uuid}", headers=_HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    description = drop_nulls(r.json()).get("description") or {}
    return sections_text([("", description.get("company") or ""),
                          ("", description.get("role") or "")])
