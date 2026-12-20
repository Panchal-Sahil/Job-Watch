"""Rippling ATS adapter."""

from urllib.parse import urlparse

from adapters.common import BROWSER_UA, HTTP, TIMEOUT
from adapters.record import drop_nulls, make_job


def fetch_rippling(board):
    """Rippling ATS public board API.
    URL like https://ats.rippling.com/<slug>/jobs -> slug."""
    segs = [s for s in urlparse(board["url"]).path.split("/") if s]
    slug = board.get("board") or (segs[0] if segs else None)
    company = board.get("name", slug)
    api = f"https://api.rippling.com/platform/api/ats/v1/board/{slug}/jobs"
    r = HTTP.get(api, headers={"User-Agent": BROWSER_UA, "Accept": "application/json"},
                     timeout=TIMEOUT)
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
