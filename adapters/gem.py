"""Gem ATS adapter.

One GraphQL query on Gem's public batch endpoint lists the board's postings. A
posting's description comes from a second query, `oatsExternalJobPosting`, by the
board id and the posting's extId: its intro, description, compensation and outro
parts, joined in the order the job page shows them. The page itself is rendered
in the browser and carries no JobPosting. A posting the list gave no extId is keyed
on its internal id instead, which the detail query doesn't know (it answers a null
posting, so `describe` gives ""); one with neither id makes no request.
"""

from urllib.parse import urlparse

from adapters.common import (HEADERS, HTTP, TIMEOUT, _slug_from_url, name_from_slug,
                             sections_text)
from adapters.record import drop_nulls, is_blank, join_places, make_job

API = "https://jobs.gem.com/api/public/graphql/batch"

QUERY = """query JobBoardList($boardId: String!) {
  oatsExternalJobPostings(boardId: $boardId) {
    jobPostings { id extId title locations { name } }
  }
  jobBoardExternal(vanityUrlPath: $boardId) { teamDisplayName }
}"""

DETAIL_QUERY = """query JobPostingDescription($boardId: String!, $extId: String!) {
  oatsExternalJobPosting(boardId: $boardId, extId: $extId) {
    descriptionHtml
    jobPostSectionHtml { introHtml outroHtml }
    compensationHtml
  }
}"""


def _graphql(operation, query, variables):
    """The `data` of one query sent to the batch endpoint. Raises when it fails."""
    resp = HTTP.post(API, json=[{
        "operationName": operation,
        "query": query,
        "variables": variables,
    }], headers=HEADERS, timeout=TIMEOUT)
    resp.raise_for_status()
    return drop_nulls(resp.json())[0]["data"]


def fetch_gem(board):
    slug = _slug_from_url(board["url"], "company", board)
    company = board.get("name", slug)
    data = _graphql("JobBoardList", QUERY, {"boardId": slug})

    board_info = data.get("jobBoardExternal") or {}
    company = board_info.get("teamDisplayName") or company

    jobs = []
    for p in data["oatsExternalJobPostings"]["jobPostings"]:
        ext_id = p.get("extId") or p.get("id")
        jobs.append(make_job(
            board, f"gem:{slug}", ext_id,
            title=p.get("title"),
            location=join_places(" ; ", (loc.get("name") for loc in p.get("locations") or [])),
            url=f"https://jobs.gem.com/{slug}/{ext_id}" if not is_blank(ext_id) else "",
            company=company,
        ))
    return jobs


def probe_entry(url, page_html, slug, on_ats):
    """On jobs.gem.com the first path segment is the company."""
    segs = [s for s in urlparse(url).path.split("/") if s]
    return {"name": name_from_slug(segs[0])} if on_ats and segs else {}


def describe(job, board):
    """The job's description, from the detail query (module docstring). Raises when
    the query fails; "" for a posting taken down (a null posting) or one with no id."""
    slug = _slug_from_url(board["url"], "company", board)
    ext_id = job["id"].removeprefix(f"gem:{slug}:")
    if "|" in ext_id:
        return ""
    data = _graphql("JobPostingDescription", DETAIL_QUERY,
                    {"boardId": slug, "extId": ext_id})
    posting = data.get("oatsExternalJobPosting") or {}
    sections = posting.get("jobPostSectionHtml") or {}
    return sections_text(("", part) for part in (
        sections.get("introHtml"), posting.get("descriptionHtml"),
        posting.get("compensationHtml"), sections.get("outroHtml")))
