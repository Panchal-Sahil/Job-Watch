"""SmartRecruiters ATS adapter.

The read is reported (common.report_read) against the latest `totalFound` from a page
with postings: a page past the end declares 0. Postings are counted by their `id`; a
row that isn't a posting object counts as received but unreadable.

The inbox step's description (`describe`) comes from the posting by id, whose
`jobAd.sections` are titled HTML parts (company description, job description,
qualifications, additional information; GDMSI, 2026-12-20), read in the order sent.
The company id is the one in the job id, which the fetch already resolved, so a vanity
board costs no page fetch. A posting that is gone answers 404.
"""

import re
from urllib.parse import urlparse

from adapters.common import (BROWSER_UA, HTTP, TIMEOUT, _slug_from_url, declared_total,
                             distinct_postings, latest_total, polite_sleep, report_read,
                             sections_text)
from adapters.record import drop_nulls, is_blank, join_places, make_job

# Vanity pages embed the real company id in widget config or SR links.
# Most-specific-first; job-link patterns require a job-id-shaped next segment.
_SR_COMPANY_RES = [
    re.compile(r"""["']company_code["']\s*:\s*["']([A-Za-z0-9_.-]+)["']"""),
    re.compile(r"\bdcr_ci=([A-Za-z0-9_.-]+)"),
    re.compile(r"smartrecruiters\.com/my-applications/([A-Za-z0-9_.-]+)"),
    re.compile(r"smartrecruiters\.com/([A-Za-z0-9_.-]+)/"
               r"(?:\d{6,}|[0-9a-f]{8}-[0-9a-f]{4}-)"),
]

# Hosts whose path segment *is* the company id — no page lookup needed.
_SR_HOST_RE = re.compile(r"(^|\.)(careers|jobs)\.smartrecruiters\.com$", re.I)


def extract_smartrecruiters_company(html):
    """Real company id from a vanity page, or None."""
    for pat in _SR_COMPANY_RES:
        m = pat.search(html or "")
        if m:
            return m.group(1)
    return None


def _resolve_vanity_company(url):
    """Fetch the vanity careers page and pull the real company id out of it."""
    r = HTTP.get(url, headers={"User-Agent": BROWSER_UA}, timeout=TIMEOUT)
    return extract_smartrecruiters_company(r.text)


def _api(company_id):
    """The company's postings endpoint; a posting is `<this>/<id>`."""
    return f"https://api.smartrecruiters.com/v1/companies/{company_id}/postings"


def fetch_smartrecruiters(board):
    """SmartRecruiters Posting API. Vanity domains need company-id resolution."""
    parsed = urlparse(board["url"])
    on_ats = bool(_SR_HOST_RE.search(parsed.netloc))
    company_id = _slug_from_url(board["url"], "company", board)

    # Vanity path segments are meaningless; resolve the real company id upfront.
    tried_resolve = False
    if not on_ats and not board.get("company"):
        company_id = _resolve_vanity_company(board["url"]) or company_id
        tried_resolve = True
    if not company_id:
        raise ValueError(f"Could not find SmartRecruiters company in: {board['url']}")

    company = board.get("name", company_id)
    jobs, rows, unreadable = [], [], 0
    offset, page_size, declared = 0, 100, None
    while True:
        r = HTTP.get(_api(company_id), headers={"User-Agent": BROWSER_UA},
                         params={"limit": page_size, "offset": offset}, timeout=TIMEOUT)
        r.raise_for_status()
        data = r.json()
        received = len(data["content"])
        postings = [p for p in drop_nulls(data)["content"] if isinstance(p, dict)]

        # Stale pinned id returns 200 + 0 jobs; re-resolve once before believing.
        if not received and offset == 0 and not on_ats and not tried_resolve:
            tried_resolve = True
            real = _resolve_vanity_company(board["url"])
            if real and real != company_id:
                company_id = real
                company = board.get("name", company_id)
                continue

        unreadable += received - len(postings)
        rows += postings
        for p in postings:
            loc = p.get("location") or {}
            jid = p.get("id")
            jobs.append(make_job(
                board, f"smartrecruiters:{company_id}", jid,
                title=p.get("name"),
                location=join_places(", ", (loc.get("city"), loc.get("region"),
                                            loc.get("country"))),
                posted=(p.get("releasedDate") or "")[:10],
                url=(f"https://jobs.smartrecruiters.com/{company_id}/{jid}"
                     if not is_blank(jid) else ""),
                company=company,
            ))
        declared = latest_total(declared, data.get("totalFound"), received)
        total = declared_total(declared, received, page_size)
        offset += page_size
        if not received or offset >= total:
            break
        polite_sleep(0.3)

    report_read(board, read=distinct_postings(rows, "id") + unreadable, total=declared,
                unreadable=unreadable)
    return jobs


def probe_entry(url, page_html, slug, on_ats):
    """Pin the company id: the first path segment on the ATS host; on a vanity
    domain that segment is meaningless, so take the id embedded in the page.
    On the ATS host the host label is just "Careers"/"Jobs", so the id verbatim
    (capitals kept: AECOM2, WesternDigital) is the better name guess."""
    if on_ats:
        segs = [s for s in urlparse(url).path.split("/") if s]
        return {"company": segs[0], "name": segs[0]} if segs else {}
    company = extract_smartrecruiters_company(page_html)
    return {"company": company} if company else {}


def describe(job, board):
    """The job's description, from the posting by id (module docstring). The id is
    `smartrecruiters:<company id>:<posting id>`. Raises when the request fails, and is
    "" for a posting with no id, which make_job keyed on its title and location instead
    (the "|" between them is never in SmartRecruiters' ids)."""
    _, company_id, posting_id = job["id"].split(":", 2)
    if "|" in posting_id:
        return ""
    r = HTTP.get(f"{_api(company_id)}/{posting_id}", headers={"User-Agent": BROWSER_UA},
                 timeout=TIMEOUT)
    r.raise_for_status()
    sections = ((drop_nulls(r.json()).get("jobAd") or {}).get("sections") or {}).values()
    return sections_text((s.get("title") or "", s.get("text") or "") for s in sections)
