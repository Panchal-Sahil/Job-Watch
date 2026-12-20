"""Tests for the job record rules (adapters/record.py): nulls, blanks and ids.

Everything goes through the board fetch function that make_fetcher builds, with the
site's response scripted by the fake HTTP layer, and checks the jobs that come out.
"""

import copy
import html
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import jobwatch
from adapters.common import fill_blank_locations
from adapters.record import drop_nulls, join_places, make_job
from tests.faults import (SAMPLES, adp_rules, fetch_offline, greenhouse_rules, icims_rules,
                          yello_rules)
from tests.fakehttp import jresp


HTTP = None  # the demo adapter's session; fetch_offline puts the fake one here


def fetch_demo(board):
    """The smallest adapter that uses every record helper, as a real one would."""
    jobs = []
    for p in drop_nulls(HTTP.get("https://demo/jobs").json()):
        jobs.append(make_job(board, "demo:acme", p.get("id"), title=p.get("title"),
                             location=join_places(" ; ", p.get("places", [])),
                             posted=p.get("posted"), url=p.get("link"),
                             company=board.get("name")))
    fill_blank_locations(board, jobs, lambda job: "Montréal, QC")
    return jobs


class TestRecords(unittest.TestCase):
    """The rules every adapter gets from the record module."""

    BOARD = {"name": " Acme ", "type": "demo", "url": "https://demo/careers"}

    def _fetch(self, *rows):
        with mock.patch.dict(jobwatch.ADAPTERS, {"demo": fetch_demo}):
            result = fetch_offline(self.BOARD, [("GET", "demo", jresp(payload=list(rows)))])
        self.assertIsNone(result.error)
        return result.jobs

    def test_every_value_is_a_trimmed_string(self):
        [job] = self._fetch({"id": 42, "title": " Dev ", "places": [" Toronto "],
                             "posted": " 2026-12-03 ", "link": " https://demo/42 "})
        self.assertEqual(job, {"id": "demo:acme:42", "title": "Dev", "location": "Toronto",
                               "posted": "2026-12-03", "url": "https://demo/42",
                               "company": "Acme"})

    def test_missing_values_are_blank_and_a_missing_url_is_the_boards(self):
        [job] = self._fetch({"id": "7", "title": None, "places": ["Toronto"], "link": None})
        self.assertEqual(job, {"id": "demo:acme:7", "title": "", "location": "Toronto",
                               "posted": "", "url": "https://demo/careers", "company": "Acme"})

    def test_empty_value_of_another_kind_is_blank(self):
        """Some sites send false or [] for text they don't have. It isn't shown."""
        for empty in (False, [], {}):
            with self.subTest(value=empty):
                [job] = self._fetch({"id": empty, "title": "Dev", "link": empty,
                                     "posted": empty, "places": [empty, "Toronto"]})
                self.assertEqual(job, {"id": "demo:acme:Dev|Toronto", "title": "Dev",
                                       "location": "Toronto", "posted": "",
                                       "url": "https://demo/careers", "company": "Acme"})

    def test_site_id_is_kept_as_given(self):
        """seen.json holds these, so a valid id is never cleaned up; 0 is an id too."""
        jobs = self._fetch({"id": "R-1 "}, {"id": 0})
        self.assertEqual([j["id"] for j in jobs], ["demo:acme:R-1 ", "demo:acme:0"])

    def test_postings_without_an_id_stay_distinct(self):
        jobs = self._fetch({"title": "Dev", "places": ["Toronto"]},
                           {"title": "QA", "places": ["Toronto"], "id": None},
                           {"title": "Dev", "places": ["Ottawa"], "id": " "},
                           {"title": " Dev", "places": ["Toronto "], "id": ""})
        ids = [j["id"] for j in jobs]
        self.assertEqual(ids[:3], ["demo:acme:Dev|Toronto", "demo:acme:QA|Toronto",
                                   "demo:acme:Dev|Ottawa"])
        self.assertEqual(ids[3], ids[0])  # same title and place: one posting

    def test_location_lookup_does_not_move_the_fallback_id(self):
        [job] = self._fetch({"title": "Dev"})
        self.assertEqual(job["location"], "Montréal, QC")
        self.assertEqual(job["id"], "demo:acme:Dev|")

    def test_blank_places_leave_no_separator(self):
        [job] = self._fetch({"id": 1, "places": [None, "", " Toronto", "  ", "Ottawa"]})
        self.assertEqual(job["location"], "Toronto ; Ottawa")

    def test_decoding_leaves_the_original_alone(self):
        sent_back = {"filters": [None, {"city": None}]}
        self.assertEqual(drop_nulls(sent_back), {"filters": [{}]})
        self.assertEqual(sent_back, {"filters": [None, {"city": None}]})

    def test_empty_list_entries_are_dropped(self):
        """Only where a list entry is empty: 0 can be an id, {} is a posting with no
        fields, and an empty field stays for the adapter to read as blank."""
        sent = [None, "", [], False, [None, ""], 0, {}, "x", {"a": "", "b": [], "c": False}]
        kept = drop_nulls(sent)
        self.assertEqual(kept, [0, {}, "x", {"a": "", "b": [], "c": False}])
        self.assertIsNot(kept[0], False)  # 0 == False


class TestBlankLocationLookup(unittest.TestCase):
    def test_whitespace_only_location_is_looked_up(self):
        """The filters and the report call it blank, so the fallback must too."""
        jobs = [{"title": "Dev", "location": " "}, {"title": "QA", "location": "Ottawa"}]
        with mock.patch("time.sleep"):
            fill_blank_locations({}, jobs, lambda job: "Toronto")
        self.assertEqual([j["location"] for j in jobs], ["Toronto", "Ottawa"])


def _parent(row, path):
    """(the dict holding a field, the field's name) for a field path in `row`, where
    "response.id" is `row["response"]["id"]`."""
    *steps, field = path.split(".")
    for step in steps:
        row = row[step]
    return row, field


class TestPostingsWithoutAnId(unittest.TestCase):
    """Each type's sample with every id field taken out of its postings."""

    ID_FIELDS = {"ashby": ["id"], "bamboohr": ["id"], "gem": ["id", "extId"],
                 "greenhouse": ["id"], "lever": ["id"], "pinpoint": ["id"],
                 "recruitee": ["id"], "rippling": ["uuid"], "workable": ["shortcode"],
                 "avature": ["id", "link"], "jazzhr": ["slug"], "jobvite": ["id"],
                 "radancy": ["id"], "teamtailor": ["guid", "link"], "yello": ["req_id"],
                 "zohorecruit": ["id"], "dayforce": ["jobPostingId"], "oracle": ["Id"],
                 "ripplematch": ["id"], "smartrecruiters": ["id"], "ukg": ["Id"],
                 "phenom": ["jobId", "jobSeqNo"], "eightfold": ["id"], "icims": ["id"],
                 "successfactors": ["response.id"], "successfactors classic": ["id"],
                 "taleo": ["id"], "taleo business-edition": ["rid"],
                 "workday": ["externalPath", "bulletFields"]}
    # Avature and Teamtailor are here because the link is also where they look for an id.
    NO_LINK_WITHOUT_THE_ID = {"avature", "bamboohr", "dayforce", "gem", "icims", "jazzhr",
                              "jobvite", "oracle", "smartrecruiters", "successfactors",
                              "taleo", "taleo business-edition", "teamtailor", "ukg", "workday",
                              "zohorecruit"}

    def test_each_is_shown_with_a_link_that_works(self):
        for kind, fields in self.ID_FIELDS.items():
            with self.subTest(type=kind):
                sample = SAMPLES[kind]
                payload = copy.deepcopy(sample.payload)
                rows = sample.rows_in(payload)
                for row in rows:
                    for path in fields:
                        holder, field = _parent(row, path)
                        if sample.empty is None:
                            del holder[field]
                        else:  # rendered into a page, so it's there but empty
                            holder[field] = sample.empty
                result = fetch_offline(sample.board, sample.serve(payload))
                self.assertIsNone(result.error)

                shown = jobwatch.choose_jobs([(sample.board, result)], set(), {}).new_jobs
                self.assertLessEqual({"Dev Intern", "QA Intern"}, {j["title"] for j in shown})
                self.assertEqual(len(shown), len(rows))
                if kind in self.NO_LINK_WITHOUT_THE_ID:
                    self.assertEqual({j["url"] for j in shown}, {sample.board["url"]})
                else:  # the site gives the link itself
                    self.assertEqual(len({j["url"] for j in shown}), len(rows))


class TestMissingJobList(unittest.TestCase):
    def test_fails_the_board(self):
        """A response with no job list is a real failure, not a board with no jobs."""
        for kind in ("adp", "ashby", "bamboohr", "dayforce", "eightfold", "gem", "greenhouse",
                     "icims careers-home", "oracle", "phenom", "ripplematch",
                     "smartrecruiters", "successfactors", "ukg", "workable", "zohorecruit"):
            sample = SAMPLES[kind]
            payload = copy.deepcopy(sample.payload)
            parent = payload
            for step in sample.rows[:-1]:
                parent = parent[step]
            parent[sample.rows[-1]] = None
            with self.subTest(type=kind):
                self.assertTrue(fetch_offline(sample.board, sample.serve(payload)).error)

    def test_fails_a_yello_board(self):
        for payload in ({"html": None, "count_on_page": 0}, {}):
            with self.subTest(payload=payload):
                self.assertTrue(fetch_offline(SAMPLES["yello"].board, [
                    ("GET", "/search", jresp(payload=payload))]).error)


class TestPagingPastEmptyRows(unittest.TestCase):
    """An empty row is dropped, but it was still one of the rows on its page."""

    # Each type's page size, and the path to the total its site declares.
    PAGED = {"adp": (20, ("meta", "totalNumber")),
             "dayforce": (25, ("search", "maxCount")),
             "eightfold": (10, ("data", "count")),
             "icims careers-home": (100, ("totalCount",)),
             "oracle": (200, ("items", 0, "TotalJobsCount")),
             "phenom": (100, ("refineSearch", "totalHits")),
             "smartrecruiters": (100, ("totalFound",)),
             "successfactors": (10, ("totalJobs",)),
             "ukg": (100, ("totalCount",))}

    def _fetch(self, kind, rows, total):
        """The board with `rows` ahead of the sample's own postings."""
        sample = SAMPLES[kind]
        payload = copy.deepcopy(sample.payload)
        sample.rows_in(payload)[:0] = rows
        *steps, last = self.PAGED[kind][1]
        holder = payload
        for step in steps:
            holder = holder[step]
        holder[last] = total
        if kind == "dayforce":  # these describe a single page
            del holder["offset"], holder["count"]
        return fetch_offline(sample.board, sample.serve(payload))

    def test_page_of_empty_rows_does_not_end_the_board(self):
        for kind, (size, _) in self.PAGED.items():
            for empty in (None, "", [], False):
                with self.subTest(type=kind, empty=empty):
                    result = self._fetch(kind, [empty] * size, size + 2)
                    self.assertIsNone(result.error)
                    self.assertEqual([j["title"] for j in result.jobs], ["Dev Intern", "QA Intern"])

    def test_full_page_with_no_total_fails_the_board(self):
        """There may be more pages, and stopping would lose them without a word. (A short
        page with no total is the whole board: the fault test covers that.)"""
        for kind, (size, _) in self.PAGED.items():
            for total in (None, "", [], False):
                with self.subTest(type=kind, total=total):
                    result = self._fetch(kind, [None] * size, total)
                    self.assertIn("no total", str(result.error))


class TestAshbyRecords(unittest.TestCase):
    def test_blank_main_location_leaves_no_separator(self):
        board = SAMPLES["ashby"].board
        for blank in ("", None):
            [job] = fetch_offline(board, [("GET", "api.ashbyhq.com", jresp(payload={"jobs": [
                {"id": "a1", "title": "Dev Intern", "location": blank,
                 "secondaryLocations": [{"location": "Toronto"}]}]}))]).jobs
            self.assertEqual(job["location"], "Toronto")


class TestOracleRecords(unittest.TestCase):
    def test_blank_main_location_leaves_no_separator(self):
        sample = SAMPLES["oracle"]
        for blank in ("", None):
            with self.subTest(main=blank):
                payload = {"items": [{"TotalJobsCount": 1, "requisitionList": [
                    {"Id": "1", "Title": "Dev Intern", "PrimaryLocation": blank,
                     "secondaryLocations": [{"Name": "Toronto"}]}]}]}
                [job] = fetch_offline(sample.board, sample.serve(payload)).jobs
                self.assertEqual(job["location"], "Toronto")


class TestDayforceRecords(unittest.TestCase):
    def test_empty_place_leaves_no_separator(self):
        sample = SAMPLES["dayforce"]
        payload = copy.deepcopy(sample.payload)
        payload["search"]["jobPostings"][0]["postingLocations"] = [
            {"cityName": ""}, {"cityName": "Toronto"}, {}]
        jobs = fetch_offline(sample.board, sample.serve(payload)).jobs
        self.assertEqual(jobs[0]["location"], "Toronto")


class TestUKGRecords(unittest.TestCase):
    def test_whitespace_only_description_falls_back_to_the_name(self):
        sample = SAMPLES["ukg"]
        payload = copy.deepcopy(sample.payload)
        payload["opportunities"][0]["Locations"] = [
            {"LocalizedDescription": " ", "LocalizedName": "Toronto"}]
        jobs = fetch_offline(sample.board, sample.serve(payload)).jobs
        self.assertEqual(jobs[0]["location"], "Toronto")


class TestGreenhouseRecords(unittest.TestCase):
    def test_no_detail_request_for_a_posting_without_an_id(self):
        """The detail URL ends in the posting's id, which a fallback id is not."""
        asked = []

        def detail(url, **kw):
            asked.append(url.rsplit("/", 1)[1])
            return jresp(payload={"offices": [{"name": "Boston"}]})

        payload = {"detail": None, "list": {"jobs": [
            {"title": "Co-op: Data", "location": {"name": None}},
            {"id": 7, "title": "Dev Intern", "location": {"name": None}}]}}
        rules = [("GET", "/v1/boards/acme/jobs/", detail), *greenhouse_rules(payload)]
        jobs = fetch_offline(SAMPLES["greenhouse"].board, rules).jobs
        self.assertEqual([j["location"] for j in jobs], ["", "Boston"])
        self.assertEqual(asked, ["7"])


class TestKeywordSearchMerge(unittest.TestCase):
    """The adapters that run one search per keyword and merge the results on the site's id."""

    # Each type's request argument holding the keyword, and its name there.
    KEYWORD = {"phenom": ("json", "keywords"), "eightfold": ("params", "query"),
               "icims careers-home": ("params", "keywords")}
    # What a posting with this id (None for no id), title and place looks like.
    ROW = {
        "phenom": lambda i, title, place: {
            "jobId": i, "title": title, "cityStateCountry": place,
            "applyUrl": f"https://careers.acme.com/job/{title}"},
        "eightfold": lambda i, title, place: {
            "id": i, "name": title, "locations": [place], "positionUrl": f"/job/{title}"},
        "icims careers-home": lambda i, title, place: {
            "data": {"req_id": i, "title": title, "full_location": place}}}

    def _search(self, kind, **found):
        """The titles and ids shown for a search per keyword in `found`, each with its
        own (id, title, place) results."""
        sample = SAMPLES[kind]
        where, name = self.KEYWORD[kind]
        rules = {}
        for term, postings in found.items():
            payload = copy.deepcopy(sample.payload)
            sample.rows_in(payload)[:] = [self.ROW[kind](*p) for p in postings]
            rules[term] = sample.serve(payload)

        def by_keyword(n):
            """Rule `n` of whichever search the request is for."""
            def answer(url, **kw):
                term = kw.get(where, {}).get(name) or next(iter(found))
                target = rules[term][n][2]
                return target(url, **kw) if callable(target) else target
            return answer

        result = fetch_offline({**sample.board, "query": list(found)}, [
            (method, needle, by_keyword(n))
            for n, (method, needle, _) in enumerate(next(iter(rules.values())))])
        self.assertIsNone(result.error)
        for job in result.jobs:
            self.assertFalse(job["id"].endswith(":None"), job["id"])
        return [(j["id"].rsplit(":", 1)[1], j["title"]) for j in result.jobs]

    def test_postings_without_an_id_survive_within_a_search_and_across_searches(self):
        for kind in self.KEYWORD:
            with self.subTest(type=kind):
                shown = self._search(
                    kind,
                    intern=[(None, "Dev Intern", "Toronto"), (None, "QA Intern", "Toronto")],
                    student=[(None, "Dev Intern", "Ottawa"), (None, "Dev Intern", "Toronto")])
                # Found twice with the same title and place, it is one posting.
                self.assertEqual(shown, [("Dev Intern|Toronto", "Dev Intern"),
                                         ("QA Intern|Toronto", "QA Intern"),
                                         ("Dev Intern|Ottawa", "Dev Intern")])

    def test_duplicate_keeps_its_place_and_the_last_search_wins(self):
        for kind in self.KEYWORD:
            with self.subTest(type=kind):
                shown = self._search(
                    kind,
                    intern=[("1", "Dev Intern", "Toronto"), ("2", "QA Intern", "Toronto")],
                    student=[("3", "Data Intern", "Toronto"), ("1", "Dev Student", "Toronto")])
                self.assertEqual(shown, [("1", "Dev Student"), ("2", "QA Intern"),
                                         ("3", "Data Intern")])


class TestPhenomRecords(unittest.TestCase):
    def _jobs(self, *rows):
        sample = SAMPLES["phenom"]
        payload = copy.deepcopy(sample.payload)
        payload["refineSearch"]["data"]["jobs"] = list(rows)
        return fetch_offline(sample.board, sample.serve(payload)).jobs

    def test_workday_posting_without_an_id_keeps_workdays_id_format(self):
        [job] = self._jobs({"title": "Dev Intern", "cityStateCountry": "Toronto", "applyUrl":
                            "https://acme.wd5.myworkdayjobs.com/site/job/Toronto/Dev/apply"})
        self.assertEqual(job["id"], "acme:Dev Intern|Toronto")
        self.assertEqual(job["url"], "https://acme.wd5.myworkdayjobs.com/site/job/Toronto/Dev")

    def test_repeat_under_another_id_format_is_one_posting(self):
        """They merge on the site's own id, which is the same in both formats."""
        jobs = self._jobs({"jobId": "R1", "title": "Dev",
                           "applyUrl": "https://careers.acme.com/R1"},
                          {"jobId": "R1", "title": "Dev",
                           "applyUrl": "https://acme.wd5.myworkdayjobs.com/site/job/R1"})
        self.assertEqual([j["id"] for j in jobs], ["acme:R1"])

    def test_posting_without_a_link_gets_the_boards(self):
        """PwC sends an empty applyUrl for some of its postings."""
        for empty in ("", None):
            with self.subTest(applyUrl=empty):
                [job] = self._jobs({"jobId": "R1", "title": "Dev", "applyUrl": empty})
                self.assertEqual(job["url"], SAMPLES["phenom"].board["url"])


class TestEightfoldRecords(unittest.TestCase):
    def test_posting_without_a_link_gets_the_boards(self):
        sample = SAMPLES["eightfold"]
        for empty in ("", None):
            with self.subTest(positionUrl=empty):
                payload = {"data": {"count": 1, "positions": [
                    {"id": 1, "name": "Dev", "positionUrl": empty}]}}
                [job] = fetch_offline(sample.board, sample.serve(payload)).jobs
                self.assertEqual(job["url"], sample.board["url"])


class TestICIMSRecords(unittest.TestCase):
    def test_no_location_lookup_for_a_posting_without_a_job_page(self):
        """Its link is the board's, where the first location is another posting's."""
        rows = copy.deepcopy(SAMPLES["icims"].payload)
        rows[0].update(id="", location="")
        asked = []

        def job_page(url, **kw):
            asked.append(url)
            return jresp(text="")

        rules = [icims_rules(rows)[0], ("GET", "/jobs/", job_page)]
        jobs = fetch_offline(SAMPLES["icims"].board, rules).jobs
        self.assertEqual([(j["id"], j["location"]) for j in jobs],
                         [("icims:acme:Dev Intern|", ""), ("icims:acme:1002", "Ottawa, ON")])
        self.assertEqual(asked, [])

    def test_careers_home_posting_with_no_fields_has_no_none_in_its_id(self):
        sample = SAMPLES["icims careers-home"]
        for empty in ({}, {"data": None}, {"data": {}}):
            with self.subTest(row=empty):
                payload = {"totalCount": 1, "jobs": [empty]}
                [job] = fetch_offline(sample.board, sample.serve(payload)).jobs
                self.assertEqual((job["id"], job["url"]),
                                 ("icims:careers.acme.com:|", sample.board["url"]))


class TestSuccessFactorsRecords(unittest.TestCase):
    def _jobs(self, *responses):
        sample = SAMPLES["successfactors"]
        payload = {"totalJobs": len(responses),
                   "jobSearchResult": [{"response": r} for r in responses]}
        result = fetch_offline(sample.board, sample.serve(payload))
        self.assertIsNone(result.error)
        return result.jobs

    def test_board_with_a_posting_without_an_id_returns_all_its_postings(self):
        jobs = self._jobs({"id": 7, "unifiedStandardTitle": "Dev Intern",
                           "jobLocationShort": "Toronto, ON"},
                          {"unifiedStandardTitle": "QA Intern", "jobLocationShort": "Ottawa, ON"})
        self.assertEqual([(j["id"], j["url"]) for j in jobs], [
            ("sf:careers.acme.com:7", "https://careers.acme.com/job/Dev%20Intern/7-en_US"),
            ("sf:careers.acme.com:QA Intern|Ottawa, ON", SAMPLES["successfactors"].board["url"])])

    def test_null_in_a_location_list_is_not_written_as_none(self):
        [job] = self._jobs({"id": 7, "unifiedStandardTitle": "Dev Intern",
                            "jobLocationShort": ["Toronto, ON", None, "Remote, CA"]})
        self.assertEqual(job["location"], "Toronto, ON; Remote, CA")

    def test_filters_read_from_the_page_go_back_as_the_page_wrote_them(self):
        """They are sent to the site, so drop_nulls must not touch them."""
        facets = {"custCountryRegion": ["Canada", None], "dept": None, "custArea": []}
        landing = ("<script>var appParams = {locale: \"en_US\", categoryId: \"\", "
                   f"facetFilters: '{json.dumps(facets)}'}};</script>")
        bodies = []

        def page(url, data, **kw):
            bodies.append(json.loads(data))
            return jresp(payload=SAMPLES["successfactors"].payload)

        result = fetch_offline(SAMPLES["successfactors"].board, [
            ("POST", "/services/recruiting/v1/jobs", page),
            ("GET", "careers.acme.com/search", jresp(text=landing))])
        self.assertIsNone(result.error)
        self.assertEqual(bodies[0]["facetFilters"], facets)


class TestWorkdayRecords(unittest.TestCase):
    def _jobs(self, *rows, total=None):
        sample = SAMPLES["workday"]
        payload = {**sample.payload, "list": {"total": len(rows) if total is None else total,
                                              "jobPostings": list(rows)}}
        result = fetch_offline(sample.board, sample.serve(payload))
        self.assertIsNone(result.error)
        return result.jobs

    def _rows(self):
        return SAMPLES["workday"].rows_in(SAMPLES["workday"].payload)

    def test_page_0_of_empty_rows_does_not_end_the_board(self):
        """An empty row is dropped, but page 0 still had rows, so the later pages are read."""
        dev, qa = self._rows()[:2]
        for empty in (None, "", [], False):
            with self.subTest(empty=empty):
                jobs = self._jobs(*[empty] * 20, dev, qa)
                self.assertEqual([j["title"] for j in jobs], ["Dev Intern", "QA Intern"])

    def test_total_sent_as_empty_reads_page_0_alone(self):
        """As a missing total does today: no fan-out, and no failed board."""
        for total in ("", [], False):
            with self.subTest(total=total):
                jobs = self._jobs(self._rows()[0], total=total)
                self.assertEqual([j["id"] for j in jobs], ["acme:R101"])

    def test_pathless_posting_keys_on_its_listed_title_and_location(self):
        """No path, so no detail lookup and no link: the key is the trimmed listed title
        and location, and the link is the board's."""
        board_url = SAMPLES["workday"].board["url"]
        jobs = self._jobs({"title": " Dev Intern ", "locationsText": " Toronto "},
                          {"title": "Dev Intern", "locationsText": "Ottawa"})
        self.assertEqual([(j["id"], j["location"], j["url"]) for j in jobs], [
            ("acme:Dev Intern|Toronto", "Toronto", board_url),
            ("acme:Dev Intern|Ottawa", "Ottawa", board_url)])


class TestLinksBuiltFromAMissingField(unittest.TestCase):
    """Recruitee and Pinpoint build a link when the site leaves it out. With nothing
    to build it from, it is the board's, not a link that goes nowhere."""

    def _url(self, kind, **row):
        sample = SAMPLES[kind]
        [job] = fetch_offline(sample.board, sample.serve({sample.rows[0]: [row]})).jobs
        return job["url"]

    def test_recruitee(self):
        self.assertEqual(self._url("recruitee", id=1, title="Dev"), "https://acme.recruitee.com/")
        self.assertEqual(self._url("recruitee", title="Dev", slug="dev"),
                         "https://acme.recruitee.com/o/dev")

    def test_pinpoint(self):
        self.assertEqual(self._url("pinpoint", id=1, title="Dev"), "https://acme.pinpointhq.com/")
        self.assertEqual(self._url("pinpoint", title="Dev", path="/en/p1"),
                         "https://acme.pinpointhq.com/en/p1")


class TestLocationsDecodedOnce(unittest.TestCase):
    """JazzHR's and each of Avature's location sources comes out with its HTML entities
    decoded exactly once: text that shows an entity keeps it."""

    ONCE = {"Montr&eacute;al": "Montréal", "Montr&amp;eacute;al": "Montr&eacute;al"}

    def _check(self, board, page, expected="{}"):
        """`page` is the site's markup, and `expected` the location it should give, both
        with {} where the place name goes."""
        for markup, text in self.ONCE.items():
            with self.subTest(markup=markup):
                rules = [("GET", "acme", jresp(text=page.replace("{}", markup)))]
                [job] = fetch_offline(board, rules).jobs
                self.assertEqual(job["location"], expected.replace("{}", text))

    def _check_article(self, location, expected="{}", subtitle=""):
        self._check(SAMPLES["avature"].board, (
            '<article class="article article--result"><div class="article__header__text">'
            '<h3 class="article__header__text__title"><a href="https://jobs.acme.com/J/53291">'
            f'Dev</a></h3><div class="article__header__text__subtitle">{subtitle}</div></div>'
            f'{location}</article>'), expected)

    def test_jazzhr(self):
        self._check(SAMPLES["jazzhr"].board, (
            '<tr id="row_job_20260710175648_AB"><td><a class="job_title_link" '
            'href="/apply/jobs/details/hKQA?&">Dev</a></td><td>{}, QC, Canada</td></tr>'),
            "{}, QC, Canada")

    def test_avature_city_state_and_country(self):
        self._check_article('<span class="list-item-jobCity">{}</span>'
                            '<span class="list-item-jobState">{}</span>'
                            '<span class="list-item-jobCountry">{}</span>', "{}, {}, {}")

    def test_avature_location_text(self):
        self._check_article('<span class="list-item-location">{}, Canada</span>', "{}, Canada")

    def test_avature_labelled_subtitle(self):
        self._check_article("", "{}, Canada", subtitle=(
            "<p><span>City:</span> {}</p><p><span>Country:</span> Canada</p>"))

    def test_avature_unlabelled_subtitle(self):
        self._check_article("", "Canada, {}", subtitle="<span>Canada · {}</span>")

    def test_avature_table_cell(self):
        self._check(SAMPLES["avature"].board, (
            '<tr><th><a class="link" data-map="job-detail-link" '
            'href="https://jobs.acme.com/JobDetail/Dev/11111">Dev</a></th>'
            '<td>\n  {}, Quebec\n</td></tr>'), "{}, Quebec")

    def test_avature_place_that_decodes_to_nothing_leaves_no_separator(self):
        self._check_article('<span class="list-item-jobCity">{}</span>'
                            '<span class="list-item-jobState">&nbsp;</span>'
                            '<span class="list-item-jobCountry">Canada</span>', "{}, Canada")


class TestAvatureRecords(unittest.TestCase):
    BOARD = SAMPLES["avature"].board

    def test_link_that_names_no_id_gives_no_id(self):
        """The link's last part is the id, unless the site left the id out. What is last
        then is a page or a title, which other postings share."""
        for tail in ("JobDetail", "JobDetail/Intern/", ""):
            link = f"https://jobs.acme.com/en_US/careers/{tail}"
            article = ('<article class="article article--result">'
                       f'<h3 class="article__header__text__title"><a href="{link}">Intern</a></h3>'
                       '<span class="list-item-location">%s</span></article>')
            row = (f'<tr><th><a data-map="job-detail-link" href="{link}">Intern</a></th>'
                   '<td>%s</td></tr>')
            for markup in (article, row):
                with self.subTest(tail=tail, markup=markup[:4]):
                    page = markup % "Toronto" + markup % "Ottawa"
                    jobs = fetch_offline(self.BOARD, [("GET", "acme", jresp(text=page))]).jobs
                    self.assertEqual([j["id"] for j in jobs],
                                     ["avature:jobs.acme.com:Intern|Toronto",
                                      "avature:jobs.acme.com:Intern|Ottawa"])
                    self.assertEqual({j["url"] for j in jobs}, {link})

    def test_empty_location_cell_is_not_read_from_the_next_one(self):
        """National Bank's next cell is "Hybrid", which no location filter would pass."""
        page = ('<tr><th><a data-map="job-detail-link" href="https://jobs.acme.com/J/11111">Intern'
                '</a></th><td></td><td>\n Hybrid\n</td></tr>')
        [job] = fetch_offline(self.BOARD, [("GET", "acme", jresp(text=page))]).jobs
        self.assertEqual((job["id"], job["location"]), ("avature:jobs.acme.com:11111", ""))

    def test_empty_link_is_not_read_from_the_next_one(self):
        """An article has other links in it (Apply), which aren't the posting's title."""
        page = ('<article class="article article--result"><h3 class="article__header__text__title">'
                '<a href="">Intern</a></h3><a href="https://jobs.acme.com/Login">Apply</a></article>')
        [job] = fetch_offline(self.BOARD, [("GET", "acme", jresp(text=page))]).jobs
        self.assertEqual((job["title"], job["url"]), ("Intern", self.BOARD["url"]))


class TestJobviteRecords(unittest.TestCase):
    def test_posting_without_a_location_cell_costs_no_other_posting(self):
        name = '<tr><td class="jv-job-list-name"><a href="/acme/job/{0}">{0} Intern</a></td>'
        page = (name.format("Dev") + "</tr>" + name.format("QA")
                + '<td class="jv-job-list-location">Ottawa</td></tr>')
        jobs = fetch_offline(SAMPLES["jobvite"].board, [("GET", "acme", jresp(text=page))]).jobs
        self.assertEqual([(j["id"], j["title"], j["location"]) for j in jobs],
                         [("jobvite:acme:Dev", "Dev Intern", ""),
                          ("jobvite:acme:QA", "QA Intern", "Ottawa")])


class TestRadancyRecords(unittest.TestCase):
    def test_second_link_to_a_posting_without_an_id_is_not_another_posting(self):
        """Alexion links each job twice: by its title, then by "View Role"."""
        sample = SAMPLES["radancy"]
        payload = copy.deepcopy(sample.payload)
        for row in payload["jobs"]:
            row["id"] = ""
        jobs = fetch_offline(sample.board, sample.serve(payload)).jobs
        self.assertEqual([(j["id"], j["url"]) for j in jobs], [
            ("radancy:careers.acme.com:Dev Intern|Toronto, Ontario",
             "https://careers.acme.com/job/role/43991/104771"),
            ("radancy:careers.acme.com:QA Intern|Ottawa, Ontario",
             "https://careers.acme.com/job/role/43991/104772")])


class TestYelloRecords(unittest.TestCase):
    BOARD = SAMPLES["yello"].board

    def _rows(self, **first):
        rows = copy.deepcopy(SAMPLES["yello"].payload["jobs"])
        rows[0].update(first)
        return rows

    def test_no_location_lookup_for_a_posting_without_a_requisition_id(self):
        """The lookup tells the job page's id from its location by the requisition id,
        which a fallback id is not."""
        asked = []

        def job_page(url, **kw):
            asked.append(url)
            return jresp(text='<div class="details-top__title"><h1>Role</h1>'
                              '<span>1771580</span><span>CAN-Ottawa</span></div>')

        rows = self._rows(req_id="", title="Co-op: Data")
        search = yello_rules({"jobs": rows, "more_requisitions": False})[0]
        jobs = fetch_offline(self.BOARD, [search, ("GET", "/jobs/", job_page)]).jobs
        self.assertEqual([(j["id"], j["location"]) for j in jobs],
                         [("yello:B1:Co-op: Data|", ""), ("yello:B1:1771580", "CAN-Ottawa")])
        self.assertEqual(asked, ["https://acme.yello.co/jobs/E42oZS?job_board_id=B1"])

    def test_posting_without_a_job_page_links_to_the_board(self):
        rows = self._rows(slug="")
        search = yello_rules({"jobs": rows, "more_requisitions": False})[0]
        second = ("GET", "/jobs/E42oZS", jresp(status=500))
        jobs = fetch_offline(self.BOARD, [search, second]).jobs  # anything else isn't served
        self.assertEqual(jobs[0]["id"], "yello:B1:1771604")
        self.assertEqual(jobs[0]["url"], self.BOARD["url"])

    def test_missing_page_count_does_not_end_the_board_early(self):
        pages = {n: yello_rules({"jobs": [row], "count_on_page": None,
                                 "more_requisitions": n == 1})[0][2]
                 for n, row in enumerate(self._rows(), 1)}
        search = ("GET", "/search", lambda url, params, **kw: pages[params["page_number"]])
        jobs = fetch_offline(self.BOARD, [search, ("GET", "/jobs/", jresp(status=500))]).jobs
        self.assertEqual([j["id"] for j in jobs], ["yello:B1:1771604", "yello:B1:1771580"])


class TestZohoRecruitRecords(unittest.TestCase):
    def test_empty_meta_field_costs_only_the_company_name(self):
        jobs = html.escape(json.dumps(SAMPLES["zohorecruit"].payload["jobs"]))
        page = f'<input value="{jobs}" id="jobs"><input value="" id="meta">'
        result = fetch_offline(SAMPLES["zohorecruit"].board,
                               [("GET", "acme", jresp(text=page))])
        self.assertIsNone(result.error)
        self.assertEqual([j["company"] for j in result.jobs], ["acme", "acme"])


class TestADPRecords(unittest.TestCase):
    BOARD = {"name": "Acme", "type": "adp", "cid": "c1", "url": "https://acme.com/careers"}

    @staticmethod
    def _req(title, item=None, place="Toronto, ON, CA"):
        return {"itemID": item, "requisitionTitle": title, "postDate": "2026-12-03T16:48:00",
                "requisitionLocations": [{"nameCode": {"shortName": place}}]}

    def _fetch(self, reqs):
        return fetch_offline(self.BOARD, adp_rules({"jobRequisitions": reqs,
                                                    "meta": {"totalNumber": len(reqs)}}))

    def test_two_postings_without_an_id_are_both_shown(self):
        result = self._fetch([self._req("Dev Intern"), self._req("QA Intern")])
        chosen = jobwatch.choose_jobs([(self.BOARD, result)], set(), {})
        self.assertEqual([j["title"] for j in chosen.new_jobs], ["Dev Intern", "QA Intern"])
        # No id, so no link to the posting itself.
        self.assertEqual({j["url"] for j in chosen.new_jobs}, {"https://acme.com/careers"})

    def test_whitespace_only_id_is_no_id(self):
        [job] = self._fetch([self._req("Dev Intern", item=" ")]).jobs
        self.assertEqual(job["id"], "adp:c1:Dev Intern|Toronto, ON, CA")
        self.assertEqual(job["url"], "https://acme.com/careers")

    def test_empty_row_does_not_cost_the_board_any_posting(self):
        """Rows are addressed by position, so a dropped row must not shift the next
        page past a posting."""
        for empty in (None, "", [], False):
            with self.subTest(value=empty):
                reqs = [self._req(f"Job {i}", item=f"i{i}") for i in range(45)]
                reqs[3] = empty
                result = self._fetch(reqs)
                self.assertIsNone(result.error)
                self.assertEqual({j["id"] for j in result.jobs},
                                 {f"adp:c1:i{i}" for i in range(45) if i != 3})

    def test_page_of_empty_rows_in_the_middle_does_not_end_the_board(self):
        for empty in (None, "", [], False):
            with self.subTest(value=empty):
                reqs = [self._req(f"Job {i}", item=f"i{i}") for i in range(25)]
                reqs[20:20] = [empty] * 20
                result = self._fetch(reqs)
                self.assertIsNone(result.error)
                self.assertEqual([j["id"] for j in result.jobs],
                                 [f"adp:c1:i{i}" for i in range(25)])

    def test_reads_up_to_the_latest_total_declared(self):
        reqs = [self._req(f"Job {i}", item=f"i{i}") for i in range(45)]
        for totals in ([45, None, None], [40, 45, 45]):
            with self.subTest(totals=totals):
                def page(url, **kw):
                    start = int(url.rsplit("$skip=", 1)[1]) - 1
                    return jresp(payload={"jobRequisitions": reqs[start:start + 20],
                                          "meta": {"totalNumber": totals[start // 20]}})
                result = fetch_offline(self.BOARD, [("GET", "job-requisitions", page)])
                self.assertIsNone(result.error)
                self.assertEqual(len(result.jobs), 45)

    def test_list_holding_only_an_empty_entry_is_an_empty_list(self):
        for empty in ("", [], False):
            with self.subTest(value=empty):
                req = {**self._req("Dev Intern", item="i1"), "requisitionLocations": [empty],
                       "customFieldGroup": {"stringFields": [empty]}}
                [job] = self._fetch([req]).jobs
                self.assertEqual((job["id"], job["location"]), ("adp:c1:i1", ""))


if __name__ == "__main__":
    unittest.main()
