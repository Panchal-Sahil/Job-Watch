"""Tests for the job record rules (adapters/record.py): nulls, blanks and ids.

Everything goes through the board fetch function that make_fetcher builds, with the
site's response scripted by the fake HTTP layer, and checks the jobs that come out.
"""

import copy
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import jobwatch
from adapters.common import fill_blank_locations
from adapters.record import drop_nulls, join_places, make_job
from tests.faults import SAMPLES, adp_rules, fetch_offline, greenhouse_rules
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


class TestPostingsWithoutAnId(unittest.TestCase):
    """Each type's sample with every id field taken out of its postings."""

    ID_FIELDS = {"ashby": ["id"], "bamboohr": ["id"], "gem": ["id", "extId"],
                 "greenhouse": ["id"], "lever": ["id"], "pinpoint": ["id"],
                 "recruitee": ["id"], "rippling": ["uuid"], "workable": ["shortcode"]}
    LINK_IS_BUILT_FROM_THE_ID = {"bamboohr", "gem"}

    def test_each_is_shown_with_a_link_that_works(self):
        for kind, fields in self.ID_FIELDS.items():
            with self.subTest(type=kind):
                sample = SAMPLES[kind]
                payload = copy.deepcopy(sample.payload)
                rows = sample.rows_in(payload)
                for row in rows:
                    for field in fields:
                        del row[field]
                result = fetch_offline(sample.board, sample.serve(payload))
                self.assertIsNone(result.error)

                shown = jobwatch.choose_jobs([(sample.board, result)], set(), {}).new_jobs
                self.assertLessEqual({"Dev Intern", "QA Intern"}, {j["title"] for j in shown})
                self.assertEqual(len(shown), len(rows))
                if kind in self.LINK_IS_BUILT_FROM_THE_ID:
                    self.assertEqual({j["url"] for j in shown}, {sample.board["url"]})
                else:  # the site gives the link itself
                    self.assertEqual(len({j["url"] for j in shown}), len(rows))


class TestMissingJobList(unittest.TestCase):
    def test_fails_the_board(self):
        """A response with no job list is a real failure, not a board with no jobs."""
        for kind in ("ashby", "bamboohr", "gem", "greenhouse", "workable"):
            sample = SAMPLES[kind]
            payload = copy.deepcopy(sample.payload)
            parent = payload
            for step in sample.rows[:-1]:
                parent = parent[step]
            parent[sample.rows[-1]] = None
            with self.subTest(type=kind):
                self.assertTrue(fetch_offline(sample.board, sample.serve(payload)).error)


class TestAshbyRecords(unittest.TestCase):
    def test_blank_main_location_leaves_no_separator(self):
        board = SAMPLES["ashby"].board
        for blank in ("", None):
            [job] = fetch_offline(board, [("GET", "api.ashbyhq.com", jresp(payload={"jobs": [
                {"id": "a1", "title": "Dev Intern", "location": blank,
                 "secondaryLocations": [{"location": "Toronto"}]}]}))]).jobs
            self.assertEqual(job["location"], "Toronto")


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

    def test_list_holding_only_an_empty_entry_is_an_empty_list(self):
        for empty in ("", [], False):
            with self.subTest(value=empty):
                req = {**self._req("Dev Intern", item="i1"), "requisitionLocations": [empty],
                       "customFieldGroup": {"stringFields": [empty]}}
                [job] = self._fetch([req]).jobs
                self.assertEqual((job["id"], job["location"]), ("adp:c1:i1", ""))


if __name__ == "__main__":
    unittest.main()
