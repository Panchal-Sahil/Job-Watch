"""Gem ATS adapter."""

from urllib.parse import urlparse

from adapters.common import HEADERS, HTTP, TIMEOUT, _slug_from_url, name_from_slug
from adapters.record import drop_nulls, is_blank, join_places, make_job

QUERY = """query JobBoardList($boardId: String!) {
  oatsExternalJobPostings(boardId: $boardId) {
    jobPostings { id extId title locations { name } }
  }
  jobBoardExternal(vanityUrlPath: $boardId) { teamDisplayName }
}"""


def fetch_gem(board):
    slug = _slug_from_url(board["url"], "company", board)
    company = board.get("name", slug)
    api = "https://jobs.gem.com/api/public/graphql/batch"
    resp = HTTP.post(api, json=[{
        "operationName": "JobBoardList",
        "query": QUERY,
        "variables": {"boardId": slug},
    }], headers=HEADERS, timeout=TIMEOUT)
    resp.raise_for_status()

    data = drop_nulls(resp.json())[0]["data"]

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
