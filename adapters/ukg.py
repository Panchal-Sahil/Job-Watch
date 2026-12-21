"""UKG Pro Recruiting (UltiPro) ATS adapter.

The read is reported (common.report_read) against the latest `totalCount` from a page
with postings: a page past the end declares 0. Postings are counted by their `Id`; a
row that isn't a posting object counts as received but unreadable.

The job page carries no JobPosting data: it hands the posting to its script as JSON, in
`new US.Opportunity.CandidateOpportunityDetail({...})`. `describe` reads that object's
`Description`. An unknown opportunity gets a page without it.
"""

import json
import re
from urllib.parse import urlparse

from adapters.common import (BROWSER_UA, HTTP, TIMEOUT, declared_total, distinct_postings,
                             html_to_text, job_page_html, latest_total, polite_sleep,
                             report_read)
from adapters.record import drop_nulls, is_blank, join_places, make_job

_PAGE_SIZE = 100


def _location(loc):
    """A location's description; some boards send it null, so fall back to its
    name, then to the city/state/country codes of its address."""
    for field in ("LocalizedDescription", "LocalizedName"):
        if not is_blank(loc.get(field)):
            return loc[field]
    addr = loc.get("Address") or {}
    return join_places(", ", (addr.get("City"), (addr.get("State") or {}).get("Code"),
                              (addr.get("Country") or {}).get("Code")))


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

    jobs, rows, unreadable, skip, declared = [], [], 0, 0, None
    while True:
        body = {"opportunitySearch": {"Top": _PAGE_SIZE, "Skip": skip, "QueryString": "",
                                      "OrderBy": [], "Filters": []}}
        r = HTTP.post(api, headers=headers, json=body, timeout=TIMEOUT)
        r.raise_for_status()
        data = r.json()
        received = len(data["opportunities"])
        postings = [p for p in drop_nulls(data)["opportunities"] if isinstance(p, dict)]
        unreadable += received - len(postings)
        rows += postings
        for p in postings:
            jid = p.get("Id")
            jobs.append(make_job(
                board, f"ukg:{tenant}", jid,
                title=p.get("Title"),
                location=join_places("; ", map(_location, p.get("Locations") or [])),
                posted=(p.get("PostedDate") or "")[:10],
                url=(f"https://{host}/{tenant}/JobBoard/{guid}/OpportunityDetail"
                     f"?opportunityId={jid}" if not is_blank(jid) else ""),
                company=company,
            ))
        declared = latest_total(declared, data.get("totalCount"), received)
        total = declared_total(declared, received, _PAGE_SIZE)
        skip += _PAGE_SIZE
        if not received or skip >= total:
            break
        polite_sleep(0.3)

    report_read(board, read=distinct_postings(rows, "Id") + unreadable, total=declared,
                unreadable=unreadable)
    return jobs


_POSTING_CALL = re.compile(r"new US\.Opportunity\.CandidateOpportunityDetail\(\s*")


def describe(job, board):
    """The job's description: the `Description` of the posting its page embeds, as
    plain text, or "" for a page without one. Raises when the page fails, or when the
    embedded posting isn't JSON."""
    page = job_page_html(job, board)
    call = _POSTING_CALL.search(page)
    if not call:
        return ""
    posting, _ = json.JSONDecoder().raw_decode(page, call.end())
    return html_to_text((drop_nulls(posting) or {}).get("Description") or "")
