"""The shared fault test's parts: every registered adapter, run offline through the
board fetch function with one field of its site's response missing (stdlib only).

Each adapter supplies one `Sample` in SAMPLES. `lost_postings` knocks its fields out
one at a time and reports what that cost the board; tests/test_faults.py runs it.
"""

import contextlib
import copy
import html
import json
import sys
from dataclasses import dataclass
from unittest import mock

import jobwatch
from adapters import common
from tests import fakehttp

CONFIG = {"request_delay_scale": 0, "workday_pod_limit": 1}


def fetch_offline(board, rules):
    """make_fetcher's fetch_board on one board, with `rules` (see FakeRequests) as its
    site. Returns the BoardResult. make_fetcher's process-wide knobs are put back."""
    module = sys.modules[jobwatch.ADAPTERS[board["type"]].__module__]
    with contextlib.ExitStack() as stack:
        for owner, knob in ((common, "DELAY_SCALE"), (jobwatch.workday_mod, "POD_LIMIT")):
            stack.enter_context(mock.patch.object(owner, knob, getattr(owner, knob)))
        stack.enter_context(fakehttp.offline(module, rules))
        return jobwatch.make_fetcher(CONFIG)(board)


@dataclass
class Sample:
    """One small valid response for an adapter: at least two postings, each with every
    field the adapter reads, all on one page and listed in the order the adapter
    returns them.

    `payload` is the response as data and `serve(payload)` the FakeRequests rules that
    answer with it. `rows` is the path to the list of postings inside `payload`, e.g.
    ("data", "jobs"). For JSON, leave `empty` as None: each value and list entry is
    nulled in turn. For HTML or XML, make `payload` the fields that `serve` renders
    into the page and set `empty=""`: each field is left empty in turn."""
    board: dict
    payload: object
    rows: tuple
    serve: object
    empty: object = None

    def rows_in(self, payload):
        """The list of postings inside `payload`."""
        for step in self.rows:
            payload = payload[step]
        return payload

    def faults(self, value=None):
        """(path, payload with that path knocked out) for every field. The list of
        postings and whatever encloses it stay: losing those is a real failure.

        With a `value`, such as the "" or [] some sites send for an empty object, each
        field and list entry gets that instead."""
        for path in _paths(self.payload):
            if path == self.rows[:len(path)]:
                continue
            broken = copy.deepcopy(self.payload)
            parent = broken
            for step in path[:-1]:
                parent = parent[step]
            if self.empty is not None and isinstance(parent[path[-1]], (dict, list)):
                continue
            parent[path[-1]] = self.empty if value is None else value
            yield path, broken

    def row_of(self, path):
        """The index of the posting `path` is in, or None when it's outside them all."""
        n = len(self.rows)
        return path[n] if len(path) > n and path[:n] == self.rows else None


def _paths(node, path=()):
    """Every path below `node`, containers included."""
    children = (node.items() if isinstance(node, dict)
                else enumerate(node) if isinstance(node, list) else ())
    for key, child in children:
        yield path + (key,)
        yield from _paths(child, path + (key,))


def lost_postings(sample, value=None):
    """What each of `sample.faults(value)` cost the board, as messages; [] when nothing
    it shouldn't. A fault may change its own posting, but not fail the board or touch
    another one."""
    whole = fetch_offline(sample.board, sample.serve(sample.payload))
    rows = sample.rows_in(sample.payload)
    if whole.error or len(rows) < 2 or len(whole.jobs) != len(rows):
        return [f"not a valid sample: {len(rows)} postings gave {len(whole.jobs)} jobs, "
                f"error {whole.error}"]

    lost = []
    for path, broken in sample.faults(value):
        result = fetch_offline(sample.board, sample.serve(broken))
        row = sample.row_of(path)
        if result.error:
            lost.append(f"{path}: board failed: {result.error}")
        elif row is None:
            # Outside the postings a field can feed them all (a company name), so only
            # their ids have to hold.
            gone = {j["id"] for j in whole.jobs} - {j["id"] for j in result.jobs}
            lost += [f"{path}: lost {i}" for i in sorted(gone)]
        else:
            lost += [f"{path}: lost or changed {j['id']}" for i, j in enumerate(whole.jobs)
                     if i != row and j not in result.jobs]
    return lost


def type_of(name):
    """The adapter type a SAMPLES key is for: "icims careers-home" is one for icims."""
    return name.split()[0]


def unaccounted(adapters, samples, not_moved):
    """What's wrong with the bookkeeping, as messages: each registered type needs a
    sample or a place on the not-moved list, and only one of the two."""
    samples = dict.fromkeys(map(type_of, samples))
    problems = [f"{t}: registered with no sample in SAMPLES"
                for t in adapters if t not in samples and t not in not_moved]
    problems += [f"{t}: has a sample, so take it off NOT_MOVED"
                 for t in samples if t in not_moved]
    problems += [f"{t}: not a registered type"
                 for t in [*samples, *not_moved] if t not in adapters]
    return problems


def adp_rules(payload):
    """Serve `payload` as ADP does: 20 rows a page from a 1-based `$skip`."""
    def page(url, **kw):
        skip = int(url.rsplit("$skip=", 1)[1])
        return fakehttp.jresp(payload=_one_page(payload, "jobRequisitions", skip - 1, 20))
    return [("GET", "job-requisitions", page)]


def _adp():
    def req(n, title, places):
        return {"itemID": f"item-{n}", "requisitionTitle": title,
                "postDate": "2026-12-03T16:48:00",
                "customFieldGroup": {"stringFields": [
                    {"nameCode": {"codeValue": "CareerCenterRefId"}, "stringValue": "x"},
                    {"nameCode": {"codeValue": "ExternalJobID"}, "stringValue": f"60000{n}"}]},
                "requisitionLocations": [{"nameCode": {"shortName": p}} for p in places]}

    return Sample(
        board={"name": "Acme", "type": "adp", "cid": "c1", "url": "https://acme.com/careers"},
        payload={"jobRequisitions": [req(1, "Dev Intern", ["Toronto, ON, CA", "Remote, CA"]),
                                     req(2, "QA Intern", ["Ottawa, ON, CA", "Remote, CA"])],
                 "meta": {"startSequence": 1, "totalNumber": 2}},
        rows=("jobRequisitions",), serve=adp_rules)


def _serving(method, needle):
    """A `serve` for a site that answers one URL with the whole payload."""
    return lambda payload: [(method, needle, fakehttp.jresp(payload=payload))]


def _ashby():
    def posting(n, title, place, second):
        return {"id": f"a{n}", "title": title, "location": place,
                "secondaryLocations": [{"location": second}, {"location": "Remote (Canada)"}],
                "publishedDate": "2026-12-01T09:00:00Z", "updatedDate": "2026-12-05T09:00:00Z",
                "jobUrl": f"https://jobs.ashbyhq.com/acme/a{n}"}

    return Sample(
        board={"name": "Acme", "type": "ashby", "url": "https://jobs.ashbyhq.com/acme"},
        payload={"jobs": [posting(1, "Dev Intern", "Vancouver", "Toronto"),
                          posting(2, "QA Intern", "Ottawa", "Montréal")]},
        rows=("jobs",), serve=_serving("GET", "api.ashbyhq.com"))


def _bamboohr():
    def posting(n, title, city):
        return {"id": f"{n}", "jobOpeningName": title,
                "location": {"city": city, "state": "Ontario"},
                "atsLocation": {"country": "Canada", "state": "Ontario", "province": "Ontario",
                                "city": city},
                "isRemote": True, "locationType": "1"}

    return Sample(
        board={"name": "Acme", "type": "bamboohr", "url": "https://acme.bamboohr.com/careers"},
        payload={"result": [posting(1, "Dev Intern", "Toronto"),
                            posting(2, "QA Intern", "Ottawa")]},
        rows=("result",), serve=_serving("GET", "acme.bamboohr.com/careers/list"))


def _gem():
    def posting(n, title, place):
        return {"id": f"int-{n}", "extId": f"ext-{n}", "title": title,
                "locations": [{"name": place}, {"name": "Remote"}]}

    return Sample(
        board={"name": "Acme", "type": "gem", "url": "https://jobs.gem.com/acme"},
        payload=[{"data": {
            "oatsExternalJobPostings": {"jobPostings": [posting(1, "Dev Intern", "Toronto"),
                                                        posting(2, "QA Intern", "Ottawa")]},
            "jobBoardExternal": {"teamDisplayName": "Acme Corp"}}}],
        rows=(0, "data", "oatsExternalJobPostings", "jobPostings"),
        serve=_serving("POST", "jobs.gem.com/api/public/graphql/batch"))


def greenhouse_rules(payload):
    """Serve `payload["list"]` as the board and `payload["detail"]` as every posting's
    own detail, whose URL is the board's plus the posting's id."""
    return [("GET", "/v1/boards/acme/jobs/", fakehttp.jresp(payload=payload["detail"])),
            ("GET", "/v1/boards/acme/jobs", fakehttp.jresp(payload=payload["list"]))]


def _greenhouse():
    def posting(n, title, place):
        return {"id": n, "title": title, "location": {"name": place},
                "updated_at": "2026-12-01T09:00:00Z",
                "absolute_url": f"https://job-boards.greenhouse.io/acme/jobs/{n}"}

    return Sample(
        board={"name": "Acme", "type": "greenhouse",
               "url": "https://job-boards.greenhouse.io/acme"},
        # The last posting has a blank location, so its detail is always read.
        payload={"list": {"jobs": [posting(1, "Dev Intern", "Toronto"),
                                   posting(2, "QA Intern", "Ottawa"),
                                   posting(3, "Data Intern", "")]},
                 "detail": {"offices": [{"name": "Boston"}, {"name": "New York"}]}},
        rows=("list", "jobs"), serve=greenhouse_rules)


def _lever():
    def posting(n, title, place):
        return {"id": f"l{n}", "text": title, "createdAt": 1764579600000,
                "categories": {"location": place, "allLocations": [place, "Remote", "London"]},
                "hostedUrl": f"https://jobs.lever.co/acme/l{n}"}

    return Sample(
        board={"name": "Acme", "type": "lever", "url": "https://jobs.lever.co/acme"},
        payload=[posting(1, "Dev Intern", "Toronto"), posting(2, "QA Intern", "Ottawa")],
        rows=(), serve=_serving("GET", "api.lever.co/v0/postings/acme"))


def _pinpoint():
    def posting(n, title, city):
        return {"id": f"{n}", "title": title, "workplace_type": "remote",
                "url": f"https://acme.pinpointhq.com/en/postings/p{n}",
                "path": f"/en/postings/p{n}",
                "location": {"city": city, "province": "Ontario", "name": "Canada - Hybrid"}}

    return Sample(
        board={"name": "Acme", "type": "pinpoint", "url": "https://acme.pinpointhq.com/"},
        payload={"data": [posting(1, "Dev Intern", "Toronto"),
                          posting(2, "QA Intern", "Ottawa")]},
        rows=("data",), serve=_serving("GET", "acme.pinpointhq.com/postings.json"))


def _recruitee():
    def offer(n, title, city):
        return {"id": n, "slug": f"offer-{n}", "title": title,
                "locations": [{"city": city, "state": "Ontario", "country": "Canada"},
                              {"city": "Montréal", "state": "Quebec", "country": "Canada"}],
                "location": f"{city}, Ontario, Canada",
                "city": city, "state_name": "Ontario", "country": "Canada", "remote": True,
                "published_at": "2026-12-11 14:02:43 UTC",
                "created_at": "2026-12-08 19:33:16 UTC",
                "careers_url": f"https://acme.recruitee.com/o/offer-{n}",
                "company_name": "Acme Corp"}

    return Sample(
        board={"type": "recruitee", "url": "https://acme.recruitee.com/"},
        payload={"offers": [offer(1, "Dev Intern", "Toronto"), offer(2, "QA Intern", "Ottawa")]},
        rows=("offers",), serve=_serving("GET", "acme.recruitee.com/api/offers/"))


def _rippling():
    def posting(n, title, place):
        return {"uuid": f"r{n}", "name": title, "workLocation": {"label": place},
                "url": f"https://ats.rippling.com/acme/jobs/r{n}"}

    return Sample(
        board={"name": "Acme", "type": "rippling", "url": "https://ats.rippling.com/acme/jobs"},
        payload=[posting(1, "Dev Intern", "Toronto"), posting(2, "QA Intern", "Ottawa")],
        rows=(), serve=_serving("GET", "api.rippling.com/platform/api/ats/v1/board/acme/jobs"))


def _workable():
    def posting(n, title, city):
        return {"shortcode": f"W{n}", "title": title, "city": city, "state": "Ontario",
                "country": "Canada", "published_on": "2026-12-01",
                "url": f"https://apply.workable.com/j/W{n}",
                "shortlink": f"https://apply.workable.com/j/W{n}"}

    return Sample(
        board={"type": "workable", "url": "https://apply.workable.com/acme"},
        payload={"name": "Acme Corp", "jobs": [posting(1, "Dev Intern", "Toronto"),
                                               posting(2, "QA Intern", "Ottawa")]},
        rows=("jobs",), serve=_serving("GET", "api/v1/widget/accounts/acme"))


def _jazzhr():
    def serve(rows):
        return [("GET", "acme.applytojob.com/apply/jobs", fakehttp.jresp(text="".join(
            f'<tr id="row_job_{r["stamp"]}_AB{n}" class="resumator_even_row"><td>'
            f'<a class="job_title_link" href="/apply/jobs/details/{r["slug"]}?&">{r["title"]}</a>'
            '<br /><span class="resumator_department">Engineering</span></td>'
            f'<td>\n\t{r["location"]}\t</td></tr>' for n, r in enumerate(rows))))]

    return Sample(
        board={"name": "Acme", "type": "jazzhr", "url": "https://acme.applytojob.com/apply"},
        payload=[{"slug": "hKQA66W5Ad", "title": "Dev Intern", "location": "Toronto, ON, Canada",
                  "stamp": "20260710175648"},
                 {"slug": "XcUOPF2PGf", "title": "QA Intern", "location": "Ottawa, ON, Canada",
                  "stamp": "20260601120000"}],
        rows=(), serve=serve, empty="")


def _jobvite():
    def serve(rows):
        return [("GET", "jobs.jobvite.com/acme", fakehttp.jresp(text="".join(
            f'<tr><td class="jv-job-list-name"><a href="/acme/job/{r["id"]}">{r["title"]}</a></td>'
            f'<td class="jv-job-list-location">\n  {r["city"]},\n  {r["state"]}\n</td></tr>'
            for r in rows)))]

    return Sample(
        board={"name": "Acme", "type": "jobvite", "url": "https://jobs.jobvite.com/acme"},
        payload=[{"id": "oLwqAfw1", "title": "Dev Intern", "city": "Toronto", "state": "ON"},
                 {"id": "oUvqAfw9", "title": "QA Intern", "city": "Ottawa", "state": "ON"}],
        rows=(), serve=serve, empty="")


def _teamtailor():
    def item(r):
        return (f'<item><title>{r["title"]}</title><pubDate>{r["posted"]}</pubDate>'
                f'<link>{r["link"]}</link><guid>{r["guid"]}</guid><tt:locations><tt:location>'
                f'<tt:name>{r["office"]}</tt:name><tt:city>{r["city"]}</tt:city>'
                f'<tt:country>{r["country"]}</tt:country></tt:location></tt:locations></item>')

    def serve(payload):
        return [("GET", "careers.acme.com/jobs.rss", fakehttp.jresp(text=(
            '<rss version="2.0" xmlns:tt="https://teamtailor.com/locations"><channel>'
            f'<title>{payload["title"]}</title>{"".join(map(item, payload["items"]))}'
            '</channel></rss>')))]

    def posting(n, title, city):
        return {"guid": f"7db923f7-{n}", "title": title, "office": "Head Office", "city": city,
                "country": "Canada", "posted": "Mon, 14 Dec 2026 10:21:11 +0100",
                "link": f"https://careers.acme.com/jobs/887972{n}-role"}

    return Sample(
        board={"type": "teamtailor", "url": "https://careers.acme.com/jobs"},
        payload={"title": "Acme", "items": [posting(1, "Dev Intern", "Toronto"),
                                            posting(2, "QA Intern", "Ottawa")]},
        rows=("items",), serve=serve, empty="")


def _zohorecruit():
    def serve(payload):
        return [("GET", "acme.zohorecruit.com/jobs/Careers", fakehttp.jresp(text="".join(
            f'<input type="hidden" value="{html.escape(json.dumps(payload[name]))}" id="{name}">'
            for name in ("jobs", "meta"))))]

    def posting(n, title, city):
        return {"id": f"61265700{n}", "Posting_Title": title, "Job_Opening_Name": title,
                "City": city, "State": "Ontario", "Country": "Canada",
                "Date_Opened": "2026-12-01"}

    return Sample(
        board={"type": "zohorecruit", "url": "https://acme.zohorecruit.com/jobs/Careers"},
        payload={"jobs": [posting(1, "Dev Intern", "Toronto"), posting(2, "QA Intern", "Ottawa")],
                 "meta": {"org_info": {"company_name": "Acme Corp"}}},
        rows=("jobs",), serve=serve)


def _avature():
    def serve(rows):
        return [("GET", "jobs.acme.com", fakehttp.jresp(text="".join(
            '<article class="article article--result"><h3 class="article__header__text__title">'
            f'<a class="link" href="{r["link"]}">\n {r["title"]}\n</a></h3>'
            f'<span class="list-item-location"><span class="list-item-jobCity">{r["city"]}</span>'
            f'<span class="list-item-jobState">{r["state"]}</span>'
            f'<span class="list-item-jobCountry">{r["country"]}</span></span>'
            f'<span class="list-item-jobId">Job ID: {r["id"]}</span>'
            f'<a href="{r["link"]}">Apply</a></article>' for r in rows)))]

    def posting(n, title, city):
        return {"id": f"5329{n}", "title": title, "city": city, "state": "Ontario",
                "country": "Canada",
                "link": f"https://jobs.acme.com/en_US/careers/JobDetail/Role/5329{n}"}

    return Sample(
        board={"name": "Acme", "type": "avature",
               "url": "https://jobs.acme.com/en_US/careers/SearchJobs/"},
        payload=[posting(1, "Dev Intern", "Toronto"), posting(2, "QA Intern", "Ottawa")],
        rows=(), serve=serve, empty="")


def _radancy():
    # Each job is linked twice, as on Alexion's board.
    def serve(payload):
        return [("GET", "careers.acme.com/search-jobs", fakehttp.jresp(text=(
            f'<section id="search-results" data-total-job-results="{payload["total"]}" '
            f'data-total-pages="{payload["pages"]}">' + "".join(
                f'<a href="{r["link"]}" data-job-id="{r["id"]}"><h2 class="job-title">'
                f'{r["title"]}</h2><span class="job-location">{r["location"]}</span></a>'
                f'<a href="{r["link"]}" data-job-id="{r["id"]}"><span>View Role</span></a>'
                for r in payload["jobs"]) + "</section>")))]

    def posting(n, title, place):
        return {"id": f"10477{n}", "title": title, "location": place,
                "link": f"/job/role/43991/10477{n}"}

    return Sample(
        board={"name": "Acme", "type": "radancy", "url": "https://careers.acme.com/search-jobs"},
        payload={"total": "2", "pages": "1",
                 "jobs": [posting(1, "Dev Intern", "Toronto, Ontario"),
                          posting(2, "QA Intern", "Ottawa, Ontario")]},
        rows=("jobs",), serve=serve, empty="")


def yello_rules(payload):
    """Serve `payload["jobs"]` as the search fragment and each one's own page, which is
    where its location is."""
    def job_page(r):
        return fakehttp.jresp(text=(
            '<div class="details-top__title pull-left"><h1 lang="en">Role</h1>'
            f'<span>{r["req_id"]}</span><span>{r["location"]}</span></div>'))

    fragment = "".join(
        '<li class="search-results__item"><div class="search-results__jobinfo pull-left">'
        f'<a class="search-results__req_title" href="/jobs/{r["slug"]}?job_board_id=B1">'
        f'{r["title"]}</a><div><span>{r["req_id"]}</span></div></div>'
        f'<div class="search-results__post-time pull-right">{r["posted"]}</div></li>'
        for r in payload["jobs"])
    search = {**{k: v for k, v in payload.items() if k != "jobs"}, "html": fragment}
    return [("GET", "/job_boards/B1/search", fakehttp.jresp(payload=search)),
            *(("GET", f"/jobs/{r['slug']}?", job_page(r)) for r in payload["jobs"])]


def _yello():
    return Sample(
        board={"name": "Acme", "type": "yello", "url": "https://acme.yello.co/job_boards/B1"},
        payload={"count_on_page": 2, "more_requisitions": False,
                 "display_count_text": "2 Results", "jobs": [
            {"slug": "o8Guf6", "title": "Dev Intern", "req_id": "1771604", "posted": "NEW",
             "location": "CAN-Toronto"},
            {"slug": "E42oZS", "title": "QA Intern", "req_id": "1771580", "posted": "2d",
             "location": "CAN-Ottawa"}]},
        rows=("jobs",), serve=yello_rules, empty="")


def _one_page(payload, rows, start, size):
    """`payload` with its `rows` list cut down to the page of `size` that begins at `start`."""
    if not payload.get(rows):
        return payload
    return {**payload, rows: payload[rows][start:start + size]}


def _oracle():
    def serve(payload):
        def page(url, params, **kw):
            offset = int(params["finder"].rsplit("offset=", 1)[1])
            return fakehttp.jresp(payload={**payload, "items": [
                _one_page(item, "requisitionList", offset, 200) for item in payload["items"]]})
        return [("GET", "acme.fa.ca2.oraclecloud.com/hcmRestApi", page)]

    def req(n, title, place):
        return {"Id": f"{n}", "Title": title, "PostedDate": "2026-12-01",
                "PrimaryLocation": place,
                "secondaryLocations": [{"Name": "Remote, Canada"}, {"Name": "Boston, MA"}]}

    return Sample(
        board={"name": "Acme", "type": "oracle", "url": "https://acme.fa.ca2.oraclecloud.com"
                                                        "/hcmUI/CandidateExperience/en/sites/CX_1"},
        payload={"items": [{"TotalJobsCount": 2,
                            "requisitionList": [req(1, "Dev Intern", "Toronto, ON"),
                                                req(2, "QA Intern", "Ottawa, ON")]}]},
        rows=("items", 0, "requisitionList"), serve=serve)


def _smartrecruiters():
    def serve(payload):
        def page(url, params, **kw):
            return fakehttp.jresp(payload=_one_page(payload, "content", params["offset"], 100))
        return [("GET", "api.smartrecruiters.com/v1/companies/Acme/postings", page)]

    def posting(n, title, city):
        return {"id": f"74400{n}", "name": title, "releasedDate": "2026-12-01T09:00:00.000Z",
                "location": {"city": city, "region": "ON", "country": "ca"}}

    return Sample(
        board={"name": "Acme", "type": "smartrecruiters",
               "url": "https://careers.smartrecruiters.com/Acme"},
        payload={"totalFound": 2, "content": [posting(1, "Dev Intern", "Toronto"),
                                              posting(2, "QA Intern", "Ottawa")]},
        rows=("content",), serve=serve)


def _ukg():
    def serve(payload):
        def page(url, json, **kw):
            skip = json["opportunitySearch"]["Skip"]
            return fakehttp.jresp(payload=_one_page(payload, "opportunities", skip, 100))
        return [("POST", "ACME1000/JobBoard/abc-guid/JobBoardView/LoadSearchResults", page)]

    def posting(n, title, city):
        address = {"City": city, "State": {"Code": "ON"}, "Country": {"Code": "CAN"}}
        return {"Id": f"guid-{n}", "Title": title, "PostedDate": "2026-12-01T09:00:00.000Z",
                "Locations": [{"LocalizedDescription": f"{city} Office", "LocalizedName": city,
                               "Address": address},
                              {"LocalizedDescription": None, "LocalizedName": None,
                               "Address": address}]}

    return Sample(
        board={"name": "Acme", "type": "ukg",
               "url": "https://recruiting.ultipro.ca/ACME1000/JobBoard/abc-guid/"},
        payload={"totalCount": 2, "opportunities": [posting(1, "Dev Intern", "Toronto"),
                                                    posting(2, "QA Intern", "Ottawa")]},
        rows=("opportunities",), serve=serve)


def _dayforce():
    def serve(payload):
        def page(url, json, **kw):
            return fakehttp.jresp(payload=_one_page(payload["search"], "jobPostings",
                                                    json["paginationStart"], 25))
        csrf = {"csrfToken": payload["csrfToken"]}
        return [("GET", "/api/auth/csrf", fakehttp.jresp(payload=csrf)),
                ("POST", "/api/geo/acme/jobposting/search", page),
                ("GET", "jobs.dayforcehcm.com", fakehttp.jresp(text="<html>landing</html>"))]

    def posting(n, title, city):
        return {"jobPostingId": n, "jobTitle": title,
                "postingStartTimestampUTC": "2026-12-01T09:00:00Z",
                "postingLocations": [{"cityName": city, "stateCode": "ON",
                                      "formattedAddress": f"{city}, ON, Canada"},
                                     {"cityName": None, "stateCode": None,
                                      "formattedAddress": "Remote, Canada"}]}

    return Sample(
        board={"name": "Acme", "type": "dayforce",
               "url": "https://jobs.dayforcehcm.com/en-CA/acme/CANDIDATEPORTAL"},
        payload={"csrfToken": "tok123",
                 "search": {"offset": 0, "count": 2, "maxCount": 2,
                            "jobPostings": [posting(1, "Dev Intern", "Toronto"),
                                            posting(2, "QA Intern", "Ottawa")]}},
        rows=("search", "jobPostings"), serve=serve)


def _ripplematch():
    def posting(n, title, place):
        return {"id": f"rm{n}", "companyName": "Acme Corp", "roleName": title,
                "locations": [place, "Remote"], "postedDate": "2026-12-01T09:00:00.357272",
                "applyUrl": f"https://app.ripplematch.com/v2/public/job/rm{n}"}

    return Sample(
        board={"name": "Acme", "type": "ripplematch", "company": "Acme Corp",
               "url": "https://app.ripplematch.com/v2/public/company/acme"},
        payload={"jobs": [posting(1, "Dev Intern", "Toronto"), posting(2, "QA Intern", "Ottawa")],
                 "pagination": {"page": 1, "total_items": 2, "has_next": False}},
        rows=("jobs",), serve=_serving("GET", "app.ripplematch.com/api/public/jobs/unified"))


def _phenom():
    def serve(payload):
        def page(url, json, **kw):
            rs = payload["refineSearch"]
            return fakehttp.jresp(payload={"refineSearch": {
                **rs, "data": _one_page(rs["data"], "jobs", json["from"], 100)}})
        landing = f'<script>var phApp = {json.dumps(payload["phApp"])};</script>'
        return [("GET", "careers.acme.com/ca/en/search-results", fakehttp.jresp(text=landing)),
                ("POST", "careers.acme.com/widgets", page)]

    def posting(n, title, place):
        return {"jobId": f"J{n}", "jobSeqNo": f"ACMEJ{n}", "title": title,
                "multi_location": [place, "Remote, Canada"], "cityStateCountry": place,
                "cityState": place, "location": place, "postedDate": "2026-12-01T00:00:00.000Z",
                "dateCreated": "2026-12-01T00:00:00.000Z",
                "applyUrl": f"https://careers.acme.com/job/J{n}/apply"}

    return Sample(
        board={"name": "Acme", "type": "phenom",
               "url": "https://careers.acme.com/ca/en/search-results"},
        payload={"phApp": {"widgetApiEndpoint": "https://careers.acme.com/widgets",
                           "baseUrl": "https://careers.acme.com/ca/en/", "locale": "en_ca",
                           "country": "ca", "pageId": "page1"},
                 "refineSearch": {"totalHits": 2, "data": {"jobs": [
                     posting(1, "Dev Intern", "Toronto, Ontario"),
                     posting(2, "QA Intern", "Ottawa, Ontario")]}}},
        rows=("refineSearch", "data", "jobs"), serve=serve)


def _eightfold():
    def serve(payload):
        def page(url, params, **kw):
            return fakehttp.jresp(payload={"data": _one_page(
                payload["data"], "positions", params["start"], 10)})
        landing = '<meta name="_csrf" content="tok"><script>{"domain":"acme.com"}</script>'
        return [("GET", "careers.acme.com/api/pcsx/search", page),
                ("GET", "careers.acme.com/careers", fakehttp.jresp(text=landing))]

    def position(n, title, place):
        return {"id": n, "name": title, "locations": [place, "Remote"],
                "standardizedLocations": [f"{place}, CA"], "postedTs": 1764547200,
                "creationTs": 1764547200, "positionUrl": f"/careers/job/{n}"}

    return Sample(
        board={"name": "Acme", "type": "eightfold", "url": "https://careers.acme.com/careers"},
        payload={"data": {"count": 2, "positions": [position(1, "Dev Intern", "Toronto, ON"),
                                                    position(2, "QA Intern", "Ottawa, ON")]}},
        rows=("data", "positions"), serve=serve)


def icims_rules(rows):
    """Serve `rows` as a classic iCIMS portal's cards. The job pages name no location."""
    return [("GET", "careers-acme.icims.com/jobs/search", fakehttp.jresp(text="".join(
                '<li class="iCIMS_JobCardItem">'
                f'<a href="https://careers-acme.icims.com/jobs/{r["id"]}/role/job?in_iframe=1">'
                f'<h3>{r["title"]}</h3></a>'
                f'<span class="field-label">Job Locations</span> <span >{r["location"]}</span>'
                f'<span>Posted Date</span> <span title="{r["posted"]}">2 days ago</span></li>'
                for r in rows))),
            ("GET", "careers-acme.icims.com/jobs/", fakehttp.jresp(text=""))]


def _icims():
    return Sample(
        board={"name": "Acme", "type": "icims",
               "url": "https://careers-acme.icims.com/jobs/search"},
        payload=[{"id": "1001", "title": "Dev Intern", "location": "Toronto, ON",
                  "posted": "12/1/2026 2:33 PM"},
                 {"id": "1002", "title": "QA Intern", "location": "Ottawa, ON",
                  "posted": "12/2/2026 2:33 PM"}],
        rows=(), serve=icims_rules, empty="")


def _icims_careers_home():
    def serve(payload):
        def page(url, params, **kw):
            return fakehttp.jresp(payload=_one_page(
                payload, "jobs", (params["page"] - 1) * 100, 100))
        return [("GET", "careers.acme.com/api/jobs", page)]

    def row(n, title, place):
        return {"data": {"req_id": f"R{n}", "slug": f"{n}", "title": title,
                         "full_location": place, "location_name": place,
                         "posted_date": "2026-12-01T09:00:00+0000"}}

    return Sample(
        board={"name": "Acme", "type": "icims", "url": "https://careers.acme.com/"},
        payload={"totalCount": 2, "jobs": [row(1, "Dev Intern", "Toronto, ON"),
                                           row(2, "QA Intern", "Ottawa, ON")]},
        rows=("jobs",), serve=serve)


def successfactors_rules(payload):
    """Serve `payload` as a Career Site Builder jobs API: 10 rows a page from `pageNumber`."""
    def page(url, data, **kw):
        number = json.loads(data)["pageNumber"]
        return fakehttp.jresp(payload=_one_page(payload, "jobSearchResult", number * 10, 10))
    return [("POST", "careers.acme.com/services/recruiting/v1/jobs", page),
            ("GET", "careers.acme.com/search", fakehttp.jresp(text="<html>landing</html>"))]


def _successfactors():
    def item(n, title, place):
        return {"response": {"id": n, "unifiedStandardTitle": title, "urlTitle": title,
                             "jobLocationShort": [place, "Remote, CA"],
                             "unifiedStandardStart": "2026-12-01"}}

    return Sample(
        board={"name": "Acme", "type": "successfactors", "url": "https://careers.acme.com/search/"},
        payload={"totalJobs": 2, "jobSearchResult": [item(1, "Dev Intern", "Toronto, ON"),
                                                     item(2, "QA Intern", "Ottawa, ON")]},
        rows=("jobSearchResult",), serve=successfactors_rules)


def successfactors_classic_rules(rows):
    """Serve `rows` as a classic RMK site's tiles, all on one page, with a search page
    declaring how many there are. The jobs API isn't there, so it isn't a modern site."""
    tiles = "".join(
        f'<li class="job-tile job-id-{r["id"]}" data-url="{r["link"]}">'
        f'<span class="section-title title">{r["title"]}</span>'
        f'<span class="job-location">{r["location"]}</span></li>' for r in rows)
    search = ('<span class="paginationLabel" aria-label="Results">'
              f'Results <b>1 – {len(rows)}</b> of <b>{len(rows)}</b></span>')
    return [("POST", "careers.acme.com/services/recruiting/v1/jobs", fakehttp.jresp(status=404)),
            ("GET", "careers.acme.com/tile-search-results", fakehttp.jresp(text=tiles)),
            ("GET", "careers.acme.com/search", fakehttp.jresp(text=search))]


def _successfactors_classic():
    return Sample(
        board={"name": "Acme", "type": "successfactors", "url": "https://careers.acme.com/search/"},
        payload=[{"id": "1101", "link": "/job/Toronto-Dev-Intern-ON/1101/", "title": "Dev Intern",
                  "location": "Toronto, ON"},
                 {"id": "1102", "link": "/job/Ottawa-QA-Intern-ON/1102/", "title": "QA Intern",
                  "location": "Ottawa, ON"}],
        rows=(), serve=successfactors_classic_rules, empty="")


def taleo_rules(rows):
    """Serve `rows` as one jobsearch.ajax page of Arup's career section, whose fields
    open with the id run (id, title, id, title, id x5). The list's size and total are
    the number of rows."""
    def fields(r):
        jid, title = r["id"], r["title"]
        return (["false", "false", jid, title, jid, title] + [jid] * 5
                + [r["location"], "false", "", "", "", "", "Civil Engineering", r["posted"],
                   "SHE0000HJ", "Apply", f"Apply for this position ({title})", jid, "true",
                   "Add to My Job Cart", jid, "false", "false"])

    meta = ["listRequisition.size", str(len(rows) or 1),
            "listRequisition.nbElements", str(len(rows))]
    text = "!$!".join(["ftlx1!|!ftlx_initTimeZoneAction_callback",
                       "!|!".join(f for r in rows for f in fields(r)), "!|!".join(meta)])
    return [("POST", "acme.taleo.net/careersection/ex/jobsearch.ajax",
             fakehttp.jresp(text=text))]


def _taleo():
    return Sample(
        board={"name": "Acme", "type": "taleo",
               "url": "https://acme.taleo.net/careersection/ex/jobsearch.ftl?lang=en"},
        payload=[{"id": "362501", "title": "Dev Intern", "location": "Canada-Ontario-Toronto",
                  "posted": "07-Dec-26"},
                 {"id": "354308", "title": "QA Intern", "location": "Canada-Ontario-Ottawa",
                  "posted": "08-Dec-26"}],
        rows=(), serve=taleo_rules, empty="")


def taleo_business_rules(rows):
    """Serve `rows` as a Business Edition career website's one page of search results,
    whose total callout is the number of rows."""
    base = "https://tre.tbe.taleo.net/tre01/ats/careers/v2"
    picker = ('<select class="form-select orderbyPicker">'
              + "".join(f"<option>{c}</option>" for c in ("Job Title", "Location", "Posted"))
              + "</select>")
    results = "".join(
        f'<div class="oracletaleocwsv2-accordion-head-info"><h4 class="oracletaleocwsv2-head-title">'
        f'<a href="{base}/viewRequisition?org=ACME&amp;cws=42&amp;rid={r["rid"]}" '
        f'class="viewJobLink">{r["title"]}</a></h4>\n'
        f'<div tabindex="0" >{r["location"]}</div>\n<div tabindex="0" >{r["posted"]}</div>\n'
        '</div>' for r in rows)
    return [("POST", "tre.tbe.taleo.net/tre01/ats/careers/v2/searchResults", fakehttp.jresp(text=(
        f'<span class="oracletaleocwsv2-panel-number" tabindex="0">{len(rows)}</span>{picker}'
        f'<div class="scroll">{results}</div>'
        "<script>$('#d').datepicker({dateFormat:'dd/mm/yy'});</script>")))]


def _taleo_business():
    return Sample(
        board={"name": "Acme", "type": "taleo", "url": "https://tre.tbe.taleo.net/tre01/ats/"
                                                       "careers/v2/jobSearch?cws=42&org=ACME"},
        payload=[{"rid": "9244", "title": "Dev Intern", "location": "Toronto, ON",
                  "posted": "14/12/2026"},
                 {"rid": "9278", "title": "QA Intern", "location": "Ottawa, ON",
                  "posted": "15/12/2026"}],
        rows=(), serve=taleo_business_rules, empty="")


def workday_rules(payload):
    """Serve `payload["list"]` as the CXS job list, 20 rows a page from the posted
    offset, and `payload["detail"]` as every posting's detail."""
    def page(url, json, **kw):
        return fakehttp.jresp(payload=_one_page(payload["list"], "jobPostings",
                                                json["offset"], 20))
    return [("POST", "/wday/cxs/acme/External_Careers/jobs", page),
            ("GET", "/wday/cxs/acme/External_Careers/job/",
             fakehttp.jresp(payload=payload["detail"]))]


def _workday():
    def posting(n, title, place):
        return {"title": title, "externalPath": f"/job/{place or 'Boston'}/Intern_R10{n}",
                "locationsText": place, "postedOn": "Posted 5 Days Ago",
                "bulletFields": [f"R10{n}"]}

    return Sample(
        board={"name": "Acme", "type": "workday",
               "url": "https://acme.wd5.myworkdayjobs.com/en-US/External_Careers"},
        # The second posting has a blank location, so its detail is always read.
        payload={"list": {"total": 2, "jobPostings": [posting(1, "Dev Intern", "Toronto"),
                                                      posting(2, "QA Intern", "")]},
                 "detail": {"jobPostingInfo": {
                     "location": "Boston", "additionalLocations": ["New York"],
                     "jobRequisitionLocation": {"descriptor": "Boston",
                                                "country": {"descriptor": "United States"}}}}},
        rows=("list", "jobPostings"), serve=workday_rules)


# One per adapter type. A type that reads more than one product has one for each, under
# the type and the product's name.
SAMPLES = {
    "adp": _adp(),
    "ashby": _ashby(),
    "avature": _avature(),
    "bamboohr": _bamboohr(),
    "dayforce": _dayforce(),
    "eightfold": _eightfold(),
    "gem": _gem(),
    "greenhouse": _greenhouse(),
    "icims": _icims(),
    "icims careers-home": _icims_careers_home(),
    "jazzhr": _jazzhr(),
    "jobvite": _jobvite(),
    "lever": _lever(),
    "oracle": _oracle(),
    "phenom": _phenom(),
    "pinpoint": _pinpoint(),
    "radancy": _radancy(),
    "recruitee": _recruitee(),
    "ripplematch": _ripplematch(),
    "rippling": _rippling(),
    "smartrecruiters": _smartrecruiters(),
    "successfactors": _successfactors(),
    "successfactors classic": _successfactors_classic(),
    "taleo": _taleo(),
    "taleo business-edition": _taleo_business(),
    "teamtailor": _teamtailor(),
    "ukg": _ukg(),
    "workable": _workable(),
    "workday": _workday(),
    "yello": _yello(),
    "zohorecruit": _zohorecruit(),
}

# Types not on adapters/record.py yet. Moving one means deleting its line here and
# giving it a sample above; a new adapter starts with a sample and never goes here.
NOT_MOVED = set()
