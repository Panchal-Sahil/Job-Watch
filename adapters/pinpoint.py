"""Pinpoint ATS adapter.

A Pinpoint career site serves every published posting as JSON at
<origin>/postings.json. One request, no paging. The site runs on a
<company>.pinpointhq.com tenant or on the company's own domain
(www.lifeatvena.com); both serve the same JSON, so the board URL's own origin
is the endpoint and any page on the site works as the board URL.
The JSON carries no posting date. Location is the city and province, followed by
the tenant's own label when it names more
(`Pune, Maharashtra (India - Resident - Pune)`); that label is often the only
place the country appears.
A company page that only links to its Pinpoint site isn't detected by probe:
probe the pinpointhq.com link instead.

A posting's page carries a JobPosting with all of its parts (description,
responsibilities, skills, benefits) under their headings, so `describe` reads the
page; the posting's own .json answers 406.
"""

import re
from urllib.parse import urlparse

from adapters.common import HEADERS, HTTP, TIMEOUT, job_page_description
from adapters.record import drop_nulls, is_blank, join_places, make_job


def _clean(value):
    return (value or "").strip()


def _words(text):
    return set(re.findall(r"\w+", text.lower()))


def _location(posting):
    """'City, Province', duplicates dropped ('Canada, Canada' -> 'Canada').
    The tenant's own label follows in parentheses when it names something more:
    often the country ('India - Resident - Pune') or remote work. A posting with
    no location at all is 'Remote' when its workplace type says so."""
    loc = posting.get("location") or {}
    parts = (_clean(loc.get("city")), _clean(loc.get("province")))
    place = join_places(", ", dict.fromkeys(parts))
    label = _clean(loc.get("name"))
    if label and _words(label) - _words(place):
        return f"{place} ({label})" if place else label
    return place or ("Remote" if posting.get("workplace_type") == "remote" else "")


def fetch_pinpoint(board):
    parts = urlparse(board["url"])
    host = parts.netloc.lower()
    origin = f"{parts.scheme or 'https'}://{host}"
    resp = HTTP.get(f"{origin}/postings.json", headers=HEADERS, timeout=TIMEOUT)
    resp.raise_for_status()
    jobs = []
    for posting in drop_nulls(resp.json()).get("data") or []:
        path = posting.get("path")
        jobs.append(make_job(
            board, f"pinpoint:{host}", posting.get("id"),
            title=posting.get("title"),
            location=_location(posting),
            url=posting.get("url") or (f"{origin}{path}" if not is_blank(path) else ""),
            company=board.get("name") or host,
        ))
    return jobs


def describe(job, board):
    """The job's description, from its posting page (module docstring)."""
    return job_page_description(job, board)
