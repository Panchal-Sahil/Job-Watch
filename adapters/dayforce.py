"""Dayforce (Ceridian) ATS adapter. Requires a CSRF token:
GET landing page (cookies) -> GET /api/auth/csrf -> POST search with X-CSRF-TOKEN.
"""

import re
from urllib.parse import urlparse

from adapters.common import (BROWSER_UA, TIMEOUT, declared_total, name_from_slug,
                             new_session)
from adapters.record import drop_nulls, is_blank, join_places, make_job

PAGE_SIZE = 25


def _location(loc):
    """'City, State', or the full address for a place listed without either."""
    return (join_places(", ", (loc.get("cityName"), loc.get("stateCode")))
            or loc.get("formattedAddress"))


def fetch_dayforce(board):
    parsed = urlparse(board["url"])
    host = parsed.netloc
    segs = [s for s in parsed.path.split("/") if s]

    locale = board.get("locale")
    if not locale and segs and re.fullmatch(r"[a-z]{2}-[A-Z]{2}", segs[0]):
        locale = segs[0]
        segs = segs[1:]
    locale = locale or "en-US"

    namespace = board.get("namespace") or (segs[0] if segs else None)
    job_board_code = board.get("board") or (segs[1] if len(segs) >= 2 else None)
    if not namespace or not job_board_code:
        raise ValueError(f"Could not parse Dayforce namespace/board from URL: {board['url']}")
    company = board.get("name", namespace)

    sess = new_session()
    sess.headers["User-Agent"] = BROWSER_UA
    board_page = f"https://{host}/{locale}/{namespace}/{job_board_code}"

    sess.get(board_page, timeout=TIMEOUT).raise_for_status()  # prime cookies
    csrf = sess.get(f"https://{host}/api/auth/csrf", timeout=TIMEOUT)
    csrf.raise_for_status()
    token = drop_nulls(csrf.json()).get("csrfToken") or ""

    api = f"https://{host}/api/geo/{namespace}/jobposting/search"
    headers = {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "Origin": f"https://{host}",
        "Referer": board_page,
        "X-CSRF-TOKEN": token,
    }

    jobs, start, total = [], 0, None
    while True:
        body = {
            "clientNamespace": namespace,
            "jobBoardCode": job_board_code,
            "cultureCode": locale,
            "searchText": "",
            "distanceUnit": 0 if locale.lower().startswith("fr") else 1,
            "paginationStart": start,
        }
        r = sess.post(api, headers=headers, json=body, timeout=TIMEOUT)
        r.raise_for_status()
        data = r.json()
        received = len(data["jobPostings"])
        for p in drop_nulls(data)["jobPostings"]:
            jid = p.get("jobPostingId")
            jobs.append(make_job(
                board, f"dayforce:{namespace}", jid,
                title=p.get("jobTitle"),
                location=join_places("; ", map(_location, p.get("postingLocations") or [])),
                posted=(p.get("postingStartTimestampUTC") or "")[:10],
                url=f"{board_page}/jobs/{jid}" if not is_blank(jid) else "",
                company=company,
            ))
        start = (data.get("offset") or start) + (data.get("count") or received)
        total = declared_total(data.get("maxCount") or total, received, PAGE_SIZE)
        if not received or start >= total:
            break
    return jobs


def probe_entry(url, page_html, slug, on_ats):
    """On jobs.dayforcehcm.com the namespace (first segment after the locale) names the company."""
    segs = [s for s in urlparse(url).path.split("/") if s]
    if segs and re.fullmatch(r"[a-z]{2}-[A-Z]{2}", segs[0]):
        segs = segs[1:]
    return {"name": name_from_slug(segs[0])} if on_ats and segs else {}
