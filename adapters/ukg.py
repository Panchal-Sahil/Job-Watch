"""UKG Pro Recruiting (UltiPro) ATS adapter."""

from urllib.parse import urlparse

from adapters.common import BROWSER_UA, HTTP, polite_sleep, TIMEOUT


def _location(loc):
    """A location's description; some boards send it null, so fall back to its
    name, then to the city/state/country codes of its address."""
    if loc.get("LocalizedDescription"):
        return loc["LocalizedDescription"]
    if loc.get("LocalizedName"):
        return loc["LocalizedName"]
    addr = loc.get("Address") or {}
    parts = [addr.get("City"), (addr.get("State") or {}).get("Code"),
             (addr.get("Country") or {}).get("Code")]
    return ", ".join(p for p in parts if p)


def fetch_ukg(board):
    """UKG Pro Recruiting (UltiPro) public job board API.
    URL like https://recruiting.ultipro.ca/<TENANT>/JobBoard/<guid>/ -> both."""
    parsed = urlparse(board["url"])
    host = parsed.netloc
    segs = [s for s in parsed.path.split("/") if s]
    tenant = segs[0]
    guid = segs[segs.index("JobBoard") + 1] if "JobBoard" in segs else segs[2]
    company = board.get("name", tenant)
    api = (f"https://{host}/{tenant}/JobBoard/{guid}/JobBoardView/LoadSearchResults")
    headers = {"User-Agent": BROWSER_UA, "Accept": "application/json",
               "Content-Type": "application/json"}

    jobs, skip, total = [], 0, None
    while True:
        body = {"opportunitySearch": {"Top": 100, "Skip": skip, "QueryString": "",
                                      "OrderBy": [], "Filters": []}}
        r = HTTP.post(api, headers=headers, json=body, timeout=TIMEOUT)
        r.raise_for_status()
        data = r.json()
        opps = data.get("opportunities", [])
        for p in opps:
            locs = "; ".join(filter(None, map(_location, p.get("Locations") or [])))
            jid = p.get("Id")
            jobs.append({
                "id": f"ukg:{tenant}:{jid}",
                "title": (p.get("Title") or "").strip(),
                "location": locs,
                "posted": (p.get("PostedDate") or "")[:10],
                "url": f"https://{host}/{tenant}/JobBoard/{guid}/OpportunityDetail?opportunityId={jid}",
                "company": company,
            })
        if total is None:
            total = data.get("totalCount", 0)
        skip += 100
        if not opps or skip >= total:
            break
        polite_sleep(0.3)
    return jobs
