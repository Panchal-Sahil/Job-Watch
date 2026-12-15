"""Recruitee ATS adapter.

A Recruitee career site (<company>.recruitee.com) serves every published offer
as JSON at <origin>/api/offers/. One request, no paging.
Each offer lists its locations as structured city/state/country fields, read as
one "City, State, Country" per office
(`Waterloo, Ontario, Canada; Markham, Ontario, Canada`).
A company page that only links to its Recruitee site isn't detected by probe:
probe the recruitee.com link instead.
"""

from urllib.parse import urlparse

from adapters.common import HEADERS, HTTP, TIMEOUT


def _clean(value):
    return (value or "").strip()


def _place(city, state, country):
    return ", ".join(p for p in (_clean(city), _clean(state), _clean(country)) if p)


def _location(offer):
    """'City, State, Country' per listed location, joined with '; '. An offer
    listing none falls back to its own location string, then its city/state/
    country fields, then 'Remote' for a remote offer."""
    places = []
    for loc in offer.get("locations") or []:
        place = _place(loc.get("city"), loc.get("state"), loc.get("country"))
        if place and place not in places:
            places.append(place)
    return ("; ".join(places) or _clean(offer.get("location"))
            or _place(offer.get("city"), offer.get("state_name"), offer.get("country"))
            or ("Remote" if offer.get("remote") else ""))


def fetch_recruitee(board):
    parts = urlparse(board["url"])
    host = parts.netloc.lower()
    origin = f"{parts.scheme or 'https'}://{host}"
    resp = HTTP.get(f"{origin}/api/offers/", headers=HEADERS, timeout=TIMEOUT)
    resp.raise_for_status()
    jobs = []
    for offer in resp.json().get("offers") or []:
        posted = _clean(offer.get("published_at")) or _clean(offer.get("created_at"))
        jobs.append({
            # The numeric id, not the slug: a slug changes when the offer is renamed.
            "id": f"recruitee:{host}:{offer['id']}",
            "title": _clean(offer.get("title")),
            "location": _location(offer),
            "posted": posted[:10],  # "2026-12-11 14:02:43 UTC"
            "url": offer.get("careers_url") or f"{origin}/o/{offer.get('slug')}",
            "company": board.get("name") or _clean(offer.get("company_name")) or host,
        })
    return jobs
