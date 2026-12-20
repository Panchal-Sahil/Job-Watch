"""The shared fault test: one odd posting must never cost a board its other jobs.

Runs every registered adapter that has moved onto adapters/record.py against its
sample response (tests/faults.py) with each field knocked out in turn, and, for JSON,
with each field and list entry sent as an empty value of another kind.
"""

import os
import re
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from adapters import ADAPTERS
from tests.fakehttp import jresp
from tests.faults import NOT_MOVED, SAMPLES, Sample, lost_postings, type_of, unaccounted


class TestEveryAdapter(unittest.TestCase):
    def test_has_a_sample_or_is_listed_as_not_moved(self):
        self.assertEqual(unaccounted(ADAPTERS, SAMPLES, NOT_MOVED), [])

    def test_missing_field_costs_no_other_posting(self):
        for kind, sample in SAMPLES.items():
            with self.subTest(type=kind):
                self.assertEqual(sample.board["type"], type_of(kind))
                self.assertEqual(lost_postings(sample), [])

    def test_empty_value_of_another_kind_costs_no_other_posting(self):
        """Some sites send "", [] or false for an object, list or text with nothing in
        it, as a field or as a list entry. An HTML or XML sample has no such values."""
        for kind, sample in SAMPLES.items():
            if sample.empty is not None:
                continue
            for value in ("", [], False):
                with self.subTest(type=kind, value=value):
                    self.assertEqual(lost_postings(sample, value), [])


class TestUnaccounted(unittest.TestCase):
    def test_new_adapter_without_a_sample_is_reported(self):
        with mock.patch.dict(ADAPTERS, {"brandnew": lambda board: []}):
            self.assertEqual(unaccounted(ADAPTERS, SAMPLES, NOT_MOVED),
                             ["brandnew: registered with no sample in SAMPLES"])

    def test_stale_entries_are_reported(self):
        problems = unaccounted({"a": None}, samples={"a": None}, not_moved={"a", "gone"})
        self.assertEqual(problems, ["a: has a sample, so take it off NOT_MOVED",
                                    "gone: not a registered type"])


HTTP = None  # the fragile adapters' session; fetch_offline puts the fake one here


def _job(i, title):
    return {"id": f"x:{i}", "title": title, "location": "", "posted": "", "url": "",
            "company": ""}


def fetch_fragile_json(board):
    return [_job(p["id"], p["title"].strip()) for p in HTTP.get("https://x").json()["jobs"]]


def fetch_fragile_html(board):
    """Reads to the next title, so a posting with an empty one takes its neighbour's."""
    rows = re.findall(r"<li id=(\d*)>.*?<b>([^<]+)</b>", HTTP.get("https://x").text, re.S)
    return [_job(i, title) for i, title in rows]


class TestLostPostings(unittest.TestCase):
    """The fault test has to notice a fragile adapter, or passing it means nothing."""

    ROWS = [{"id": "1", "title": "Dev"}, {"id": "2", "title": "QA"}]

    def _lost(self, fetch, payload, rows, serve, value=None, **kw):
        with mock.patch.dict(ADAPTERS, {"fragile": fetch}):
            return lost_postings(Sample({"type": "fragile"}, payload, rows, serve, **kw), value)

    def test_catches_an_adapter_that_crashes_on_a_null(self):
        lost = self._lost(fetch_fragile_json, {"jobs": self.ROWS}, ("jobs",),
                          lambda payload: [("GET", "x", jresp(payload=payload))])
        self.assertEqual(len(lost), 4)  # each null row, and each null title
        self.assertIn("('jobs', 1, 'title'): board failed", "\n".join(lost))

    def test_catches_an_adapter_that_crashes_on_an_empty_list_entry(self):
        for value in ("", [], False):
            with self.subTest(value=value):
                lost = "\n".join(self._lost(
                    fetch_fragile_json, {"jobs": self.ROWS}, ("jobs",),
                    lambda payload: [("GET", "x", jresp(payload=payload))], value))
                for row in (0, 1):
                    self.assertIn(f"('jobs', {row}): board failed", lost)

    def test_catches_markup_where_an_empty_field_swallows_the_next_posting(self):
        def serve(rows):
            return [("GET", "x", jresp(text="".join(
                f"<li id={r['id']}><b>{r['title']}</b></li>" for r in rows)))]

        lost = self._lost(fetch_fragile_html, self.ROWS, (), serve, empty="")
        self.assertEqual(lost, ["(0, 'title'): lost or changed x:2"])

    def test_rejects_a_sample_the_adapter_cannot_read_whole(self):
        lost = self._lost(fetch_fragile_json, {"jobs": self.ROWS[:1]}, ("jobs",),
                          lambda payload: [("GET", "x", jresp(payload=payload))])
        self.assertIn("not a valid sample", lost[0])


if __name__ == "__main__":
    unittest.main()
