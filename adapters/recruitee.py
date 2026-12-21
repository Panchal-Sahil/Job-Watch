"""Recruitee ATS adapter.

A Recruitee career site (<company>.recruitee.com) serves every published offer
as JSON at <origin>/api/offers/. One request, no paging.
Each offer lists its locations as structured city/state/country fields, read as
one "City, State, Country" per office
(`Waterloo, Ontario, Canada; Markham, Ontario, Canada`).
A company page that only links to its Recruitee site isn't detected by probe:
probe the recruitee.com link instead.

The inbox step's description (`describe`) comes from the offer page's schema.org
JobPosting data (huaweicanada.recruitee.com, 2026-12-20).
"""

from urllib.parse import urlparse

from adapters.common import HEADERS, HTTP, job_page_description, TIMEOUT
from adapters.record import drop_nulls, is_blank, join_places, make_job


def _clean(value):
    return (value or "").strip()


def _location(offer):
    """'City, State, Country' per listed location, joined with '; '. An offer
    listing none falls back to its own location string, then its city/state/
    country fields, then 'Remote' for a remote offer."""
    places = (join_places(", ", (loc.get("city"), loc.get("state"), loc.get("country")))
              for loc in offer.get("locations") or [])
    return (join_places("; ", dict.fromkeys(places)) or _clean(offer.get("location"))
            or join_places(", ", (offer.get("city"), offer.get("state_name"),
                                  offer.get("country")))
            or ("Remote" if offer.get("remote") else ""))


def fetch_recruitee(board):
    parts = urlparse(board["url"])
    host = parts.netloc.lower()
    origin = f"{parts.scheme or 'https'}://{host}"
    resp = HTTP.get(f"{origin}/api/offers/", headers=HEADERS, timeout=TIMEOUT)
    resp.raise_for_status()
    jobs = []
    for offer in drop_nulls(resp.json()).get("offers") or []:
        posted = _clean(offer.get("published_at")) or _clean(offer.get("created_at"))
        slug = offer.get("slug")
        jobs.append(make_job(
            # The numeric id, not the slug: a slug changes when the offer is renamed.
            board, f"recruitee:{host}", offer.get("id"),
            title=offer.get("title"),
            location=_location(offer),
            posted=posted[:10],  # "2026-12-11 14:02:43 UTC"
            url=offer.get("careers_url") or (f"{origin}/o/{slug}" if not is_blank(slug) else ""),
            company=board.get("name") or _clean(offer.get("company_name")) or host,
        ))
    return jobs


def describe(job, board):
    """The job's description, from its offer page (module docstring)."""
    return job_page_description(job, board)
