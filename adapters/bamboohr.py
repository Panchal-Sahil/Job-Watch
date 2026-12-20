"""BambooHR ATS adapter.

Fetches the whole board in one request from the public /careers/list JSON. A
remote posting has no office address, so its location is the region BambooHR
lists for the role, with a "(Remote)" suffix (e.g. "Toronto, Ontario, Canada
(Remote)").
"""

from urllib.parse import urlparse

from adapters.common import BROWSER_UA, HTTP, TIMEOUT
from adapters.record import drop_nulls, is_blank, join_places, make_job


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
    r = HTTP.get(f"https://{host}/careers/list",
                     headers={"User-Agent": BROWSER_UA, "Accept": "application/json"},
                     timeout=TIMEOUT)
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
