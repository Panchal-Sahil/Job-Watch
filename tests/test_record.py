"""Tests for the job record rules (adapters/record.py): nulls, blanks and ids.

Everything goes through the board fetch function that make_fetcher builds, with the
site's response scripted by the fake HTTP layer, and checks the jobs that come out.
"""

import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import jobwatch
from adapters.common import fill_blank_locations
from adapters.record import drop_nulls, join_places, make_job
from tests.faults import adp_rules, fetch_offline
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


class TestBlankLocationLookup(unittest.TestCase):
    def test_whitespace_only_location_is_looked_up(self):
        """The filters and the report call it blank, so the fallback must too."""
        jobs = [{"title": "Dev", "location": " "}, {"title": "QA", "location": "Ottawa"}]
        with mock.patch("time.sleep"):
            fill_blank_locations({}, jobs, lambda job: "Toronto")
        self.assertEqual([j["location"] for j in jobs], ["Toronto", "Ottawa"])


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

    def test_null_row_does_not_cost_the_board_any_posting(self):
        """Rows are addressed by position, so a dropped null must not shift the next
        page past a posting."""
        reqs = [self._req(f"Job {i}", item=f"i{i}") for i in range(45)]
        reqs[3] = None
        result = self._fetch(reqs)
        self.assertIsNone(result.error)
        self.assertEqual({j["id"] for j in result.jobs},
                         {f"adp:c1:i{i}" for i in range(45) if i != 3})


if __name__ == "__main__":
    unittest.main()
