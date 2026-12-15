"""Workday ATS adapter.

The board URL (<tenant>.wdN.myworkdayjobs.com/[locale/]<site>) gives the CXS jobs
endpoint; pin `"site"` (or `"tenant"`) when the URL doesn't yield it. The whole
board is fetched and filtered locally: no search text or location filter is sent.

One query serves at most 2000 postings (`_CAP`); past that, an offset returns
page 0 again. A board whose page 0 reports 2000 is split into slices on its own
facets, splitting a slice again until each is under the cap, and the slices are
merged by posting path (`_fetch_capped`). Only single-valued non-location facets
(job category, job type, ...) are sliced on. Location facets are skipped because
HR mis-tags countries, so slicing on them drops postings. Multi-valued facets like
Skills are skipped because their slices overlap and multiply the requests. A slice
no facet can narrow is read only up to the cap, so a board like Accenture (39k
postings, most in one Software Engineering slice) still comes back short. A board
under 2000 costs no extra requests.

The list view can say "N Locations" for a multi-office posting, or omit the
location entirely (some tenants never fill it). Either way the adapter reads the
real locations from that job's detail endpoint, one request per job, and only for
titles the advisory `title_ok` says could pass the filters. Within that gate, a
blank location is looked up whatever `resolve_multi_location` says (a blank can
only be shown as "[location unknown]"); "N Locations" only when it is set. If the list
view had no location and the detail's `location` and `additionalLocations` are
blank too (Ryan), the last resort is the detail's `jobRequisitionLocation`, read
as "<descriptor>, <country>".
"""

import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

from adapters.common import HEADERS, HTTP, polite_sleep, TIMEOUT

# Workday collapses multi-office postings into "2 Locations" placeholders.
_MULTI_LOC_RE = re.compile(r"^\d+\s+locations?$", re.IGNORECASE)

_PAGE_LIMIT = 20  # server-enforced; limit=21+ is a hard 400

# One query serves at most 2000 postings: `total` reports 2000 and any offset
# past it returns page 0 again (Accenture, 2026-12-08), so a bigger board is
# fetched in facet slices. A facet lists at most 55 values; a longer list is cut.
_CAP = 2000
_FACET_VALUES_SHOWN = 55
# A facet whose counts sum past its slice puts postings under several values
# (Skills). Its slices overlap: on Accenture, 3835 requests for 79% coverage, so
# it is not split on. The slack absorbs counts that move between two queries.
_OVERLAP_SLACK = 0.01
_LOCATION_FACET = re.compile(
    r"countr|locat|region|state|province|jurisdiction|city|site|distance", re.IGNORECASE)

# Workday throttles by pod, not tenant — a single shared pool drew 429s from
# multiple wd5 tenants while wd3 was fine. Per-pod pools isolate the queues.
# 8 threads stays below the ~19 concurrent requests that never triggered throttling.
_PAGE_WORKERS = 8
_POOLS = {}
_POOLS_LOCK = threading.Lock()

# Limits how many boards on the same pod fetch concurrently from the outer pool.
# Without it, 20+ boards sharing wd5 fire page-0 simultaneously and draw 429s.
# At 6: 6 boards × 1 page-0 + 8 paging threads stays under the safe ~19 threshold.
POD_LIMIT = 6
_SEMS = {}
_SEMS_LOCK = threading.Lock()


def _sem_for(host):
    key = _pod(host)
    with _SEMS_LOCK:
        sem = _SEMS.get(key)
        if sem is None:
            sem = _SEMS[key] = threading.Semaphore(POD_LIMIT)
        return sem

# Absolute seconds, not scaled by DELAY_SCALE — the server is telling us to wait.
_MAX_ATTEMPTS = 4
_BACKOFF = 2.0
_MAX_BACKOFF = 30.0


def _pod(host):
    """Last three host labels — acme.wd5.myworkdayjobs.com and
    other.wd5.myworkdayjobs.com share one pod and one rate limit."""
    return ".".join(host.split(".")[-3:])


def _pool_for(host):
    key = _pod(host)
    with _POOLS_LOCK:
        pool = _POOLS.get(key)
        if pool is None:
            pool = _POOLS[key] = ThreadPoolExecutor(
                max_workers=_PAGE_WORKERS, thread_name_prefix=f"wd-{key}")
        return pool


_RETRYABLE = (429, 502, 503, 520)


def _request(send):
    """Call `send()` (one HTTP request), retrying transient errors. Non-retryable
    statuses are left for the caller (underscore-tenant retry inspects 404/422)."""
    for attempt in range(_MAX_ATTEMPTS):
        resp = send()
        if resp.status_code not in _RETRYABLE or attempt == _MAX_ATTEMPTS - 1:
            return resp
        try:
            wait = float(resp.headers.get("Retry-After", ""))
        except (TypeError, ValueError):
            wait = 0
        time.sleep(min(max(wait, _BACKOFF * 2 ** attempt), _MAX_BACKOFF))
    return resp


def _post_page(endpoint, offset, facets=None):
    """POST one page of the job list, narrowed by `facets` ({param: [value id]})."""
    body = {"appliedFacets": facets or {}, "limit": _PAGE_LIMIT, "offset": offset,
            "searchText": ""}
    return _request(lambda: HTTP.post(endpoint, headers=HEADERS, json=body, timeout=TIMEOUT))


def _resolve_locations(host, tenant, site, ext, last_resort=False):
    """Fetch a job's detail endpoint; return its `location` and
    `additionalLocations` joined, or "" on failure. With `last_resort` (the list
    view gave no location at all), a detail whose two are blank falls back to
    `jobRequisitionLocation`."""
    try:
        detail = f"https://{host}/wday/cxs/{tenant}/{site}{ext}"
        resp = _request(lambda: HTTP.get(detail, headers=HEADERS, timeout=TIMEOUT))
        resp.raise_for_status()
        # `or` and not a .get default: a JSON null would raise below, and the
        # except would discard the locations that are there.
        info = resp.json().get("jobPostingInfo") or {}
        locs = [(info.get("location") or "").strip()] + [
            (loc or "").strip() for loc in info.get("additionalLocations") or []
        ]
        resolved = ", ".join(loc for loc in locs if loc)
        return resolved or (_requisition_location(info) if last_resort else "")
    except Exception:
        return ""


def _requisition_location(info):
    """Last resort for a detail whose `location` and `additionalLocations` are
    blank (Ryan): `jobRequisitionLocation` as "<descriptor>, <country>"."""
    req = info.get("jobRequisitionLocation") or {}
    country = req.get("country") or {}
    parts = [(req.get("descriptor") or "").strip(), (country.get("descriptor") or "").strip()]
    return ", ".join(p for p in parts if p)


def _job_key(ext, bullets, title_location):
    """The posting's dedup key: the bullet holding its requisition id.

    `bulletFields` order varies by tenant — the req id may come after a location
    (Parsons) or a label like "Spotlight Job" (Intel) — so pick the bullet that
    the path's trailing `_<req id>` names, allowing a `-<digits>` repost suffix
    (`_R00344639-1`). Match on the tail alone: a bullet anywhere in the path could
    be a city, and stripping `-<digits>` from the tail would break `R-172665`.
    Falls back to the first bullet, and to the whole path when there are none.

    A posting without a path (none seen live yet; preventive) can't name its
    req-id bullet, so it keys on all its bullets, lest a city listed first give
    every posting there one id; with no bullets either, on `title_location`.

    A JSON null among the bullets (none seen live yet; preventive) is dropped
    first, so it can't raise or become the key "None"."""
    bullets = [b for b in bullets or () if b is not None]
    if not ext:
        return "|".join(bullets) if bullets else title_location
    if not bullets:
        return ext
    tail = ext.removesuffix("/apply").rsplit("/", 1)[-1].rsplit("_", 1)[-1]
    for b in bullets:
        key = b.strip()
        if key and re.fullmatch(re.escape(key) + r"(-\d+)?", tail):
            return b
    return bullets[0]


def _fetch_json(endpoint, offset, facets=None):
    """Fetch one page's whole response from the pod pool. Raises on bad status."""
    polite_sleep(0.5)
    resp = _post_page(endpoint, offset, facets)
    resp.raise_for_status()
    return resp.json()


def _fetch_page(endpoint, offset, facets=None):
    """Fetch one page's postings from the pod pool. Raises on bad status."""
    return _fetch_json(endpoint, offset, facets).get("jobPostings", [])


def _sliceable(facet):
    """A facet whose values carry counts and are not locations. That skips the
    nested location group (values without counts), `distance`, and every
    country/region/city facet: HR mis-tags countries, so slicing on them drops
    postings."""
    values = facet.get("values") or []
    return bool(values) and "count" in values[0] and not _LOCATION_FACET.search(
        f"{facet.get('facetParameter', '')} {facet.get('descriptor') or ''}")


def _choose_split(facets, applied, expected):
    """Pick the facet to split an over-cap slice on: `(param, values)`, or None.

    Only `_sliceable` facets not already applied qualify, and not one that is
    multi-valued (sums past `expected`). Of the rest, prefer the facet that
    reaches the most of the `expected` postings (a posting with no value for a
    facet is in none of its slices; a list cut short at 55 values misses the
    tail), then the most even split."""
    best, best_key = None, None
    for f in facets:
        param, values = f.get("facetParameter", ""), f.get("values")
        if param in applied or not _sliceable(f):
            continue
        counts = [v.get("count", 0) for v in values]
        total = sum(counts)
        if max(counts) >= expected or total > expected * (1 + _OVERLAP_SLACK):
            continue  # no narrower than now, or slices that overlap
        key = (min(total, expected), -max(counts))
        if best_key is None or key > best_key:
            best, best_key = (param, values), key
    return best


def _board_size(facets):
    """A capped board's real size, which `total` hides: the largest sum over its
    sliceable facets whose value list is complete (under 55 values). A facet
    some postings lack sums short of it. A multi-valued facet would overstate it,
    but the ones seen live (Skills) list 55 values, so they are skipped here."""
    sums = [sum(v.get("count", 0) for v in f["values"]) for f in facets
            if _sliceable(f) and len(f["values"]) < _FACET_VALUES_SHOWN]
    return max(sums, default=_CAP)


def _fetch_capped(pool, endpoint, root):
    """Every page of a board whose page 0 (`root`) hit the cap.

    Past `_CAP` an offset only re-reads page 0, so the query is narrowed with
    `appliedFacets` until each slice is under the cap, one level of slices at a
    time (page 0 of each slice decides whether it must split again). Then the
    remaining pages of every slice are fetched in one fan-out. A slice no facet
    can narrow is read as far as the cap allows. A slice's page 0 holds postings
    its sub-slices return again, so each posting is kept once (by
    `externalPath`, or its title and bullets when it has none) before anything
    spends a detail lookup on it."""
    pages, leaves = [], []
    level = [({}, root, _board_size(root.get("facets", [])))]
    while level:
        children = []
        for applied, data, expected in level:
            pages.append(data.get("jobPostings", []))
            total = data.get("total", 0)
            split = _choose_split(data.get("facets", []), applied, expected) \
                if total >= _CAP else None
            if split is None:
                leaves.append((applied, min(total, _CAP)))
                continue
            param, values = split
            children += [({**applied, param: [v["id"]]}, v["count"]) for v in values]
        responses = pool.map(lambda child: _fetch_json(endpoint, 0, child[0]), children)
        level = [(applied, data, size) for (applied, size), data in zip(children, responses)]
    rest = [(applied, offset) for applied, total in leaves
            for offset in range(_PAGE_LIMIT, total, _PAGE_LIMIT)]
    pages.extend(pool.map(lambda job: _fetch_page(endpoint, job[1], job[0]), rest))
    unique = {}
    for p in (p for postings in pages for p in postings):
        key = p.get("externalPath") or (p.get("title"), tuple(p.get("bulletFields") or ()))
        unique.setdefault(key, p)
    return [list(unique.values())]


def fetch_workday(board):
    """Fetch all postings from one Workday board."""
    url = board["url"]
    parsed = urlparse(url)
    host = parsed.netloc

    segs = [s for s in parsed.path.split("/") if s]
    if segs and re.fullmatch(r"[a-z]{2}-[A-Z]{2}", segs[0]):
        segs = segs[1:]  # drop locale

    tenant = board.get("tenant")
    if not tenant and len(segs) >= 2 and segs[0] == "recruiting":
        tenant = segs[1]
        segs = segs[2:]
    from_host = not tenant
    if not tenant:
        tenant = host.split(".")[0]

    site = board.get("site") or (segs[0] if segs else None)
    if not site:
        raise ValueError(f"Could not determine Workday site slug from URL: {url}")

    endpoint = f"https://{host}/wday/cxs/{tenant}/{site}/jobs"
    name = board.get("name")

    # Hostname can't carry underscores, so "vhr_genband" becomes "vhr-genband"
    # in the URL — retry once with underscores if Workday rejects it.
    retry_underscore = from_host and "-" in tenant

    # title_ok: advisory filter hint so we skip resolving locations for titles
    # that won't survive filtering. Ignoring it is always correct.
    title_ok = board.get("title_ok") or (lambda _t: True)

    with _sem_for(host):
        # Page 0 must be sequential — it settles the tenant and reports total.
        while True:
            resp = _post_page(endpoint, 0)
            if retry_underscore and resp.status_code in (404, 422):
                retry_underscore = False
                tenant = tenant.replace("-", "_")
                endpoint = f"https://{host}/wday/cxs/{tenant}/{site}/jobs"
                continue
            resp.raise_for_status()
            break
        data = resp.json()
        pages = [data.get("jobPostings", [])]
        total = data.get("total", 0)

        if pages[0] and total >= _CAP:
            pages = _fetch_capped(_pool_for(host), endpoint, data)
        elif pages[0]:
            # Total is known — fan remaining pages out in parallel.
            pages.extend(_pool_for(host).map(
                lambda off: _fetch_page(endpoint, off),
                range(_PAGE_LIMIT, total, _PAGE_LIMIT),
            ))

    jobs = []
    for postings in pages:
        for p in postings:
            ext = p.get("externalPath") or ""
            location = (p.get("locationsText") or "").strip()
            title = (p.get("title") or "").strip()
            # Key on the listed location: a detail lookup must not move the id.
            key = _job_key(ext, p.get("bulletFields"), f"{title}|{location}")
            # Some tenants' list view omits locationsText entirely (Accenture,
            # Thomson Reuters, Parsons): a blank can only show as "[location
            # unknown]", so resolve it whatever the multi-location knob says.
            needs_detail = not location or (board.get("resolve_multi_location")
                                            and _MULTI_LOC_RE.match(location))
            if ext and needs_detail and title_ok(title):
                resolved = _resolve_locations(host, tenant, site, ext,
                                              last_resort=not location)
                if resolved:
                    location = resolved
                polite_sleep(0.5)
            jobs.append(
                {
                    "id": f"{tenant}:{key}",
                    "title": title,
                    "location": location,
                    "posted": (p.get("postedOn") or "").strip(),
                    "url": f"https://{host}/{site}{ext.removesuffix('/apply')}" if ext else url,
                    "company": name or tenant,
                }
            )
    return jobs
