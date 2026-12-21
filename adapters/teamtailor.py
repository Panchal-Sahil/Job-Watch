"""Teamtailor ATS adapter.

A Teamtailor career site (on <company>.teamtailor.com or the company's own domain)
publishes every open job as an RSS feed at <origin>/jobs.rss, which its jobs page
declares as its <link rel="alternate">. One request, no paging. Only the board URL's
origin is used, so any page on the site works as the board URL.
Locations sit in the feed's `tt:` namespace as structured city/country fields,
read as one "City, Country" per office (`München, Germany; London, United Kingdom`),
else the office's own label.

The job page carries a JobPosting whose description is the feed item's
`<description>`, so `describe` reads the page rather than the whole feed.
"""

import re
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from urllib.parse import urlparse

from adapters.common import HEADERS, HTTP, TIMEOUT, job_page_description
from adapters.record import join_places, make_job

_TT = "{https://teamtailor.com/locations}"
_FEED_HEADERS = {"User-Agent": HEADERS["User-Agent"],
                 "Accept": "application/rss+xml, application/xml"}


def _text(el, tag):
    return (el.findtext(tag) or "").strip()


def _location(item):
    """'City, Country' per location, joined with '; '. A location's own label
    (`tt:name`, often a street or office name) only when both are blank."""
    places = []
    for loc in item.iter(f"{_TT}location"):
        place = join_places(", ", (_text(loc, f"{_TT}city"), _text(loc, f"{_TT}country")))
        place = place or _text(loc, f"{_TT}name")
        if place and place not in places:
            places.append(place)
    return "; ".join(places)


def _job_key(item, link):
    """The item's guid, else the numeric job id its link starts with
    (/jobs/8879726-<title slug>: the slug changes when a job is renamed), else the
    link itself. Blank when the item has neither."""
    m = re.search(r"/jobs/(\d+)", link)
    return _text(item, "guid") or (m.group(1) if m else link)


def _posted(pub):
    try:
        return parsedate_to_datetime(pub).date().isoformat()
    except (TypeError, ValueError):
        return ""


def fetch_teamtailor(board):
    parts = urlparse(board["url"])
    host = parts.netloc.lower()
    resp = HTTP.get(f"{parts.scheme or 'https'}://{host}/jobs.rss",
                    headers=_FEED_HEADERS, timeout=TIMEOUT)
    resp.raise_for_status()
    channel = ET.fromstring(resp.text).find("channel")
    company = board.get("name") or _text(channel, "title") or host
    jobs = []
    for item in channel.iter("item"):
        link = _text(item, "link")
        jobs.append(make_job(
            board, f"teamtailor:{host}", _job_key(item, link),
            title=_text(item, "title"),
            location=_location(item),
            posted=_posted(_text(item, "pubDate")),
            url=link,
            company=company,
        ))
    return jobs


def describe(job, board):
    """The job's description, from its job page (module docstring)."""
    return job_page_description(job, board)
