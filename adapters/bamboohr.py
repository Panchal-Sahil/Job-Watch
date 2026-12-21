"""BambooHR ATS adapter.

Fetches the whole board in one request from the public /careers/list JSON. A
remote posting has no office address, so its location is the region BambooHR
lists for the role, with a "(Remote)" suffix (e.g. "Toronto, Ontario, Canada
(Remote)").

The inbox step's description (`describe`) comes from the posting's own careers
detail JSON, `/careers/<id>/detail`, whose `result.jobOpening.description` is HTML
(Plurilock, 2026-12-20). A posting that is gone answers 404.
"""

from urllib.parse import urlparse

from adapters.common import BROWSER_UA, HTTP, TIMEOUT, html_to_text
from adapters.record import drop_nulls, is_blank, join_places, make_job


_HEADERS = {"User-Agent": BROWSER_UA, "Accept": "application/json"}


def _ats_location(p):
    """Fallback for postings with no office `location`: BambooHR puts the
    region of a remote posting (locationType "1") in `atsLocation` instead."""
    ats = p.get("atsLocation") or {}
    location = join_places(", ", (ats.get("city"), ats.get("state") or ats.get("province"),
                                  ats.get("country")))
    if location and (p.get("isRemote") or p.get("locationType") == "1"):
        location += " (Remote)"
    return location


def fetch_bamboohr(board):
    """BambooHR public careers API.
    URL like https://<sub>.bamboohr.com/careers -> uses that host."""
    host = urlparse(board["url"]).netloc
    sub = host.split(".")[0]
    company = board.get("name", sub)
    r = HTTP.get(f"https://{host}/careers/list", headers=_HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    jobs = []
    for p in drop_nulls(r.json())["result"]:
        office = p.get("location") or {}
        location = (join_places(", ", (office.get("city"), office.get("state")))
                    or _ats_location(p) or ("Remote" if p.get("isRemote") else ""))
        jid = p.get("id")
        jobs.append(make_job(
            board, f"bamboo:{sub}", jid,
            title=p.get("jobOpeningName"),
            location=location,
            url=f"https://{host}/careers/{jid}" if not is_blank(jid) else "",
            company=company,
        ))
    return jobs


def describe(job, board):
    """The job's description, from its detail JSON (module docstring). Raises when the
    request fails, and is "" for a posting with no id, which make_job keyed on its
    title and location instead (the "|" between them is never in BambooHR's ids)."""
    host = urlparse(board["url"]).netloc
    job_id = job["id"].removeprefix(f"bamboo:{host.split('.')[0]}:")
    if "|" in job_id:
        return ""
    r = HTTP.get(f"https://{host}/careers/{job_id}/detail", headers=_HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    opening = drop_nulls(r.json())["result"]["jobOpening"]
    return html_to_text(opening.get("description") or "")
