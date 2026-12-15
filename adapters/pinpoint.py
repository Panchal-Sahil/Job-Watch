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
"""

import re
from urllib.parse import urlparse

from adapters.common import HEADERS, HTTP, TIMEOUT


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
    parts = []
    for part in (_clean(loc.get("city")), _clean(loc.get("province"))):
        if part and part not in parts:
            parts.append(part)
    place = ", ".join(parts)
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
    for posting in resp.json().get("data") or []:
        jobs.append({
            "id": f"pinpoint:{host}:{posting['id']}",
            "title": _clean(posting.get("title")),
            "location": _location(posting),
            "posted": "",
            "url": posting.get("url") or f"{origin}{posting.get('path') or ''}",
            "company": board.get("name") or host,
        })
    return jobs
