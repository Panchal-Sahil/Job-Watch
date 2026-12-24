"""Which failing and incomplete boards are new, repeated or long-running, through
outages.compare (offline, stdlib only).

Each test plays runs in order: what every board's fetch came back with, and the date.
"""

import copy
import os
import sys
import unittest
from datetime import date, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import outages
from jobwatch import BoardResult, Shortfall

DAY = date(2026, 12, 1)
OK = "ok"
GAP = Shortfall(read=636, total=641)


def board(name, kind="icims", url=None):
    return {"name": name, "type": kind, "url": url or f"https://{name}.example"}


A, B, C = board("A"), board("B"), board("C", "phenom")


class OutagesCase(unittest.TestCase):
    def setUp(self):
        self.history = {}
        self.boards = [A, B, C]

    def play(self, day, *fetched, raw=False):
        """One run `day` days after DAY. `fetched`: (board, OK, a Shortfall or an error)."""
        results = [(b, BoardResult(b["name"], [],
                                   error=got if isinstance(got, str) and got != OK else None,
                                   shortfall=got if isinstance(got, Shortfall) else None))
                   for b, got in fetched]
        changes, self.history = outages.compare(
            results, self.history, self.boards, DAY + timedelta(days=day), raw=raw)
        return changes


class TestFailing(OutagesCase):
    def test_a_first_failure_is_new(self):
        changes = self.play(0, (A, "HTTP 503"), (B, OK))
        self.assertEqual(changes.newly_failed, [("A", "HTTP 503")])
        self.assertEqual(changes.still_failing, [])

    def test_a_repeat_collapses_even_with_another_error(self):
        self.play(0, (A, "HTTP 503"))
        for day, error in ((1, "HTTP 503"), (2, "timed out")):
            with self.subTest(error=error):
                changes = self.play(day, (A, error))
                self.assertEqual(changes.newly_failed, [])
                self.assertEqual(changes.still_failing, [("icims", 1, DAY)])

    def test_repeats_are_counted_per_type_since_the_earliest_failure(self):
        self.play(0, (B, "x"), (A, OK), (C, OK))
        self.play(3, (B, "x"), (A, "x"), (C, "x"))
        changes = self.play(4, (A, "x"), (B, "x"), (C, "x"))
        self.assertEqual(changes.still_failing, [
            ("icims", 2, DAY), ("phenom", 1, DAY + timedelta(days=3))])

    def test_a_success_ends_the_outage(self):
        self.play(0, (A, "x"))
        changes = self.play(1, (A, OK))
        self.assertEqual((changes.newly_failed, changes.still_failing), ([], []))
        changes = self.play(2, (A, "x"))
        self.assertEqual(changes.newly_failed, [("A", "x")])
        changes = self.play(3, (A, "x"))
        self.assertEqual(changes.still_failing, [("icims", 1, DAY + timedelta(days=2))])

    def test_an_incomplete_read_ends_the_outage_too(self):
        self.play(0, (A, "x"))
        self.play(1, (A, GAP))
        self.assertEqual(self.play(2, (A, "x")).newly_failed, [("A", "x")])

    def test_a_long_outage_is_named_once(self):
        named = {day: self.play(day, (A, "x")).long_failing for day in (0, 13, 15, 16, 40)}
        self.assertEqual(named, {0: [], 13: [], 15: ["A"], 16: [], 40: []})

    def test_a_long_outage_is_named_on_day_14_and_again_in_the_next_outage(self):
        self.play(0, (A, "x"))
        self.assertEqual(self.play(14, (A, "x")).long_failing, ["A"])
        self.play(15, (A, OK))
        self.play(16, (A, "x"))
        self.assertEqual(self.play(29, (A, "x")).long_failing, [])
        self.assertEqual(self.play(30, (A, "x")).long_failing, ["A"])


class TestIncomplete(OutagesCase):
    def test_a_first_gap_is_new_and_a_repeat_only_counts(self):
        changes = self.play(0, (A, GAP), (B, OK))
        self.assertEqual((changes.newly_short, changes.still_short), ([("A", GAP)], 0))
        changes = self.play(1, (A, Shortfall(read=1, total=641)), (B, GAP))
        self.assertEqual((changes.newly_short, changes.still_short), ([("B", GAP)], 1))

    def test_a_full_read_ends_the_streak(self):
        self.play(0, (A, GAP))
        changes = self.play(1, (A, OK))
        self.assertEqual((changes.newly_short, changes.still_short), ([], 0))
        self.assertEqual(self.play(2, (A, GAP)).newly_short, [("A", GAP)])

    def test_a_failure_neither_ends_nor_starts_a_streak(self):
        self.play(0, (A, GAP), (B, OK))
        changes = self.play(1, (A, "x"), (B, "x"))
        self.assertEqual((changes.newly_short, changes.still_short), ([], 0))
        self.assertEqual(changes.newly_failed, [("A", "x"), ("B", "x")])
        changes = self.play(2, (A, GAP), (B, GAP))
        self.assertEqual((changes.newly_short, changes.still_short), ([("B", GAP)], 1))


class TestHistory(OutagesCase):
    def test_a_partial_run_leaves_other_boards_alone(self):
        self.play(0, (A, "x"), (B, GAP), (C, "x"))
        changes = self.play(1, (C, OK))
        self.assertEqual((changes.still_failing, changes.still_short), ([], 0))
        changes = self.play(2, (A, "x"), (B, GAP), (C, "x"))
        self.assertEqual(changes.still_failing, [("icims", 1, DAY)])
        self.assertEqual(changes.still_short, 1)
        self.assertEqual(changes.newly_failed, [("C", "x")])

    def test_a_raw_run_reads_the_history_but_never_changes_it(self):
        self.play(0, (A, "x"), (B, GAP))
        before = copy.deepcopy(self.history)
        changes = self.play(14, (A, "x"), (B, OK), (C, "x"), raw=True)
        self.assertEqual(changes.still_failing, [("icims", 1, DAY)])
        self.assertEqual(changes.newly_failed, [("C", "x")])
        self.assertEqual(changes.long_failing, [])  # left for the next recorded run
        self.assertEqual(self.history, before)
        self.assertEqual(self.play(15, (A, "x")).long_failing, ["A"])

    def test_boards_sharing_a_name_dont_share_history(self):
        for other in (board("A", "phenom", A["url"]), board("A", url="https://other.example")):
            with self.subTest(other=other):
                self.history, self.boards = {}, [A, other]
                self.play(0, (A, "x"), (other, OK))
                changes = self.play(1, (A, "x"), (other, "y"))
                self.assertEqual(changes.newly_failed, [("A", "y")])
                self.assertEqual(changes.still_failing, [("icims", 1, DAY)])

    def test_a_board_listed_twice_is_one_board(self):
        changes = self.play(0, (A, "x"), (A, "y"), (B, "x"), (B, OK), (C, GAP), (C, OK))
        self.assertEqual(changes.newly_failed, [("A", "x")])  # B worked once
        self.assertEqual(changes.newly_short, [])             # C was read in full once
        self.assertEqual(self.play(1, (A, "x"), (A, "x")).still_failing, [("icims", 1, DAY)])

    def test_a_board_gone_from_the_config_is_dropped(self):
        self.play(0, (A, "x"), (B, "x"))
        self.boards = [B, C]
        self.play(1, (C, OK))  # a partial run drops it too
        self.boards = [A, B, C]
        changes = self.play(2, (A, "x"), (B, "x"))
        self.assertEqual(changes.newly_failed, [("A", "x")])
        self.assertEqual(changes.still_failing, [("icims", 1, DAY)])

    def test_the_inputs_are_not_changed(self):
        self.play(0, (A, "x"), (B, GAP))
        given = self.history
        before = copy.deepcopy(given)
        self.play(14, (A, "x"), (B, OK), (C, "x"))
        self.assertEqual(given, before)
        self.assertNotEqual(self.history, before)


if __name__ == "__main__":
    unittest.main()
