"""Tests for snapshot.py, the before/after harness for adapter changes (offline).

A snapshot maps each board to {job id: location} plus its fetch error; a diff of
two snapshots is what proves "other boards unchanged". Fetchers are injected, the
same shape as jobwatch.make_fetcher's fetch_board(board) -> BoardResult.
"""

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import jobwatch
import snapshot
from adapters import common


def posting(jid, location="Toronto, ON"):
    return {"id": jid, "title": "Software Intern", "location": location,
            "posted": "", "url": f"https://x/{jid}", "company": "Acme"}


def scripted(responses):
    """fetch_board stand-in. responses: {url: list of jobs, or an error string}."""
    def fetch(board):
        got = responses[board["url"]]
        if isinstance(got, str):
            return jobwatch.BoardResult(board["name"], [], got)
        return jobwatch.BoardResult(board["name"], got)
    return fetch


class TestTakeSnapshot(unittest.TestCase):
    def test_maps_each_board_to_locations_and_records_errors(self):
        boards = [{"name": "Acme", "type": "successfactors", "url": "https://a"},
                  {"name": "Bust", "type": "successfactors", "url": "https://b"}]
        fetch = scripted({"https://a": [posting("a:1"), posting("a:2", "")],
                          "https://b": "HTTP 503"})
        snap = snapshot.take_snapshot(boards, fetch, workers=2)
        self.assertEqual(snap["boards"]["Acme"],
                         {"type": "successfactors", "url": "https://a", "error": None,
                          "short": None, "jobs": {"a:1": "Toronto, ON", "a:2": ""}})
        self.assertEqual(snap["boards"]["Bust"],
                         {"type": "successfactors", "url": "https://b",
                          "error": "HTTP 503", "short": None, "jobs": {}})

    def test_stores_how_much_of_a_short_board_was_read(self):
        boards = [{"name": "Acme", "type": "adp", "url": "https://a"}]

        def fetch(board):
            return jobwatch.BoardResult(board["name"], [posting("a:1")],
                                        shortfall=jobwatch.Shortfall(read=1, total=3))

        snap = snapshot.take_snapshot(boards, fetch, workers=1)
        self.assertEqual(snap["boards"]["Acme"]["short"],
                         {"read": 1, "total": 3, "estimate": False, "unreadable": 0,
                          "limit": False, "stopped_at": None, "pages": None, "unplaced": 0})

    def test_boards_sharing_a_name_get_distinct_keys(self):
        """config.json has these: one name on two ATS types, and one board listed
        twice. Keyed by bare name, the second write would silently replace the first."""
        boards = [{"name": "Veralto", "type": "workday", "url": "https://wd"},
                  {"name": "Veralto", "type": "phenom", "url": "https://ph"},
                  {"name": "Symcor", "type": "dayforce", "url": "https://sy"},
                  {"name": "Symcor", "type": "dayforce", "url": "https://sy"}]
        fetch = scripted({"https://wd": [posting("w:1")], "https://ph": [posting("p:1")],
                          "https://sy": [posting("s:1")]})
        snap = snapshot.take_snapshot(boards, fetch, workers=2)
        self.assertEqual(set(snap["boards"]), {"Veralto (workday)", "Veralto (phenom)", "Symcor"})
        self.assertEqual(snap["boards"]["Veralto (workday)"]["jobs"], {"w:1": "Toronto, ON"})
        self.assertEqual(snap["boards"]["Veralto (phenom)"]["jobs"], {"p:1": "Toronto, ON"})

    def test_same_name_and_type_falls_back_to_url(self):
        boards = [{"name": "Acme", "type": "workday", "url": "https://one"},
                  {"name": "Acme", "type": "workday", "url": "https://two"}]
        fetch = scripted({"https://one": [], "https://two": []})
        snap = snapshot.take_snapshot(boards, fetch, workers=2)
        self.assertEqual(set(snap["boards"]), {"Acme (https://one)", "Acme (https://two)"})

    def test_adapter_still_sees_the_real_board_name(self):
        """Adapters use board["name"] as the job's company; the key must not leak in."""
        names = []

        def fetch(board):
            names.append(board["name"])
            return jobwatch.BoardResult(board["name"], [])

        boards = [{"name": "Veralto", "type": "workday", "url": "https://wd"},
                  {"name": "Veralto", "type": "phenom", "url": "https://ph"}]
        snapshot.take_snapshot(boards, fetch, workers=1)
        self.assertEqual(names, ["Veralto", "Veralto"])

    def test_progress_names_boards_by_key(self):
        boards = [{"name": "Veralto", "type": "workday", "url": "https://wd"},
                  {"name": "Veralto", "type": "phenom", "url": "https://ph"}]
        shown = []
        snapshot.take_snapshot(boards, scripted({"https://wd": [], "https://ph": []}), workers=2,
                               on_board=lambda done, total, key, *_: shown.append(key))
        self.assertCountEqual(shown, ["Veralto (workday)", "Veralto (phenom)"])


def snap(**boards):
    """Snapshot literal. Each kwarg: {id: location} or an error string."""
    out = {}
    for key, got in boards.items():
        err = got if isinstance(got, str) else None
        out[key] = {"type": "workday", "url": f"https://{key}", "error": err,
                    "jobs": {} if err else got}
    return {"boards": out}


class TestDiffSnapshots(unittest.TestCase):
    def test_reports_counts_ids_changes_and_blanks(self):
        before = snap(Acme={"1": "", "2": "Toronto", "3": " ", "4": "Ottawa"})
        after = snap(Acme={"1": "Waterloo, ON", "2": "Toronto", "3": " ", "5": ""})
        [d] = snapshot.diff_snapshots(before, after)
        self.assertEqual(d.key, "Acme")
        self.assertEqual((d.count_before, d.count_after), (4, 4))
        self.assertEqual(d.removed, ["4"])
        self.assertEqual(d.added, ["5"])
        self.assertEqual(d.changed, [("1", "", "Waterloo, ON")])
        # whitespace-only counts as blank
        self.assertEqual((d.blank_before, d.blank_after), (2, 2))
        self.assertFalse(d.unchanged)

    def test_older_file_with_a_null_location_still_diffs(self):
        """Jobs had null locations before the record module; null and "" are the
        same blank, so moving an adapter doesn't report every such job as changed."""
        before = json.loads('{"boards": {"Acme": {"type": "adp", "url": "https://a", '
                            '"error": null, "jobs": {"1": null, "2": null}}}}')
        after = snap(Acme={"1": "", "2": "Toronto"})
        [d] = snapshot.diff_snapshots(before, after)
        self.assertEqual((d.blank_before, d.blank_after), (2, 1))
        self.assertEqual(d.changed, [("2", "", "Toronto")])

    def test_failed_fetch_is_reported_not_counted_as_removals(self):
        """One 521 in the after run must not read as every job vanishing."""
        before = snap(Acme={"1": "Toronto", "2": ""})
        after = snap(Acme="HTTP 521")
        [d] = snapshot.diff_snapshots(before, after)
        self.assertEqual((d.error_before, d.error_after), (None, "HTTP 521"))
        self.assertEqual((d.removed, d.added, d.changed), ([], [], []))
        self.assertEqual((d.count_before, d.blank_before), (2, 1))
        self.assertIsNone(d.count_after)
        self.assertFalse(d.unchanged)

    def test_failed_on_both_sides_compares_nothing(self):
        [d] = snapshot.diff_snapshots(snap(Acme="timeout"), snap(Acme="HTTP 500"))
        self.assertEqual((d.error_before, d.error_after), ("timeout", "HTTP 500"))
        self.assertIsNone(d.count_before)
        self.assertFalse(d.unchanged)

    def test_board_in_only_one_snapshot(self):
        before = snap(Gone={"1": "Toronto"}, Kept={"1": "Ottawa"})
        after = snap(Kept={"1": "Ottawa"}, New={"9": ""})
        gone, kept, new = snapshot.diff_snapshots(before, after)
        self.assertEqual((gone.key, gone.missing, gone.count_before, gone.count_after),
                         ("Gone", "after", 1, None))
        self.assertEqual((new.key, new.missing, new.count_after, new.blank_after),
                         ("New", "before", 1, 1))
        self.assertEqual(gone.removed, [])  # not compared: nothing to compare against
        self.assertFalse(gone.unchanged or new.unchanged)
        self.assertTrue(kept.unchanged)
        self.assertIsNone(kept.missing)


def short(read, total, **kw):
    """A snapshot's "short" field."""
    return {"read": read, "total": total, "estimate": False, "unreadable": 0,
            "limit": False, **kw}


class TestShortSides(unittest.TestCase):
    """A snapshot says whether each board came back incomplete; a file from before that
    field existed reads as "unknown"."""

    def _boards(self, before_short, after_short):
        before, after = snap(Acme={"1": "Toronto"}), snap(Acme={"1": "Toronto"})
        for side, value in ((before, before_short), (after, after_short)):
            if value != "absent":
                side["boards"]["Acme"]["short"] = value
        return before, after

    def test_marks_the_short_side(self):
        [d] = snapshot.diff_snapshots(*self._boards(short(1, 3), None))
        self.assertEqual(d.short_before, jobwatch.Shortfall(read=1, total=3))
        self.assertIsNone(d.short_after)
        self.assertEqual(snapshot.diff_lines([d])[0],
                         "Acme: unchanged, 1 jobs, blank 0/1  (incomplete before: read 1 of 3)")

    def test_older_file_reads_as_unknown(self):
        [d] = snapshot.diff_snapshots(*self._boards("absent", short(1, 3, estimate=True)))
        self.assertEqual(d.short_before, "unknown")
        self.assertEqual(snapshot.diff_lines([d])[0],
                         "Acme: unchanged, 1 jobs, blank 0/1  "
                         "(incomplete after: read 1 of about 3; before: unknown)")

    def test_an_early_stop_is_marked(self):
        """`short()` is a file from before the page fields existed; both sides load."""
        [d] = snapshot.diff_snapshots(*self._boards(short(1, 3),
                                                    short(14, None, stopped_at=2, pages=3)))
        self.assertEqual(d.short_after, jobwatch.Shortfall(read=14, stopped_at=2, pages=3))
        self.assertEqual(snapshot.diff_lines([d])[0],
                         "Acme: unchanged, 1 jobs, blank 0/1  (incomplete before: read 1 of 3; "
                         "incomplete after: read 14 of an unknown total, stopped at page 2 of 3)")

    def test_unreadable_rows_on_a_full_read_are_marked_without_a_gap(self):
        [d] = snapshot.diff_snapshots(*self._boards(None, short(2, 2, unreadable=1)))
        self.assertEqual(snapshot.diff_lines([d])[0],
                         "Acme: unchanged, 1 jobs, blank 0/1  "
                         "(incomplete after: all 2 received, 1 couldn't be read)")

    def test_nothing_is_marked_when_neither_side_was_short(self):
        for before in ("absent", None):
            with self.subTest(before=before):
                [d] = snapshot.diff_snapshots(*self._boards(before, None))
                self.assertEqual(snapshot.diff_lines([d])[0],
                                 "Acme: unchanged, 1 jobs, blank 0/1")

    def test_changed_board_is_marked_too(self):
        before, after = self._boards(None, short(1, 2))
        after["boards"]["Acme"]["jobs"] = {"2": "Ottawa"}
        lines = snapshot.diff_lines(snapshot.diff_snapshots(before, after))
        self.assertEqual(lines[0], "Acme: 1 -> 1 jobs, blank 0/1 -> 0/1  "
                                   "(incomplete after: read 1 of 2)")


class TestDiffLines(unittest.TestCase):
    def test_report(self):
        before = snap(Acme={"1": "", "2": "Toronto", "3": "Ottawa", "4": "a", "5": "b"},
                      Bust={"1": "x"}, Kept={"1": "Ottawa"})
        after = snap(Acme={"1": "Waterloo, ON", "2": "Toronto", "3": "Ottawa, ON",
                           "6": "", "7": "", "8": ""},
                     Bust="HTTP 521", Kept={"1": "Ottawa"})
        lines = snapshot.diff_lines(snapshot.diff_snapshots(before, after), examples=2)
        self.assertEqual(lines, [
            "Acme: 5 -> 6 jobs, blank 1/5 -> 3/6",
            "  + 3 added: 6, 7, ... 1 more",
            "  - 2 removed: 4, 5",
            "  ~ 2 location(s) changed:",
            "      1: '' -> 'Waterloo, ON'",
            "      3: 'Ottawa' -> 'Ottawa, ON'",
            "Bust: fetch failed after: HTTP 521 (before: 1 jobs, blank 0/1)",
            "Kept: unchanged, 1 jobs, blank 0/1",
            "",
            "3 board(s): 1 unchanged, 1 changed, 1 failed",
        ])

    def test_missing_board_and_examples_cap(self):
        before = snap(Gone={"1": "Toronto"})
        after = snap(New={str(i): f"loc {i}" for i in range(3)})
        lines = snapshot.diff_lines(snapshot.diff_snapshots(before, after), examples=1)
        self.assertEqual(lines, [
            "Gone: only in before (1 jobs, blank 0/1)",
            "New: only in after (3 jobs, blank 0/3)",
            "",
            "2 board(s): 0 unchanged, 2 changed, 0 failed",
        ])


class TestMain(unittest.TestCase):
    """Both modes end to end, through the real make_fetcher with a fake adapter."""

    def setUp(self):
        for module, attr in ((common, "DELAY_SCALE"), (jobwatch.workday_mod, "POD_LIMIT")):
            patcher = mock.patch.object(module, attr, getattr(module, attr))
            patcher.start()
            self.addCleanup(patcher.stop)

        def fake(board):
            if board["url"] == "https://bust":
                raise RuntimeError("HTTP 503")
            return [posting("f:1"), posting("f:2", "")]

        patcher = mock.patch.dict(jobwatch.ADAPTERS, {"fake": fake})
        patcher.start()
        self.addCleanup(patcher.stop)

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.config = self.dir / "config.json"
        self.seen = self.dir / "seen.json"
        self.config.write_text(json.dumps({
            "max_workers": 2, "request_delay_scale": 0, "workday_pod_limit": 1,
            "boards": [{"name": "Good", "type": "fake", "url": "https://good"},
                       {"name": "Bust", "type": "fake", "url": "https://bust"},
                       {"name": "Other", "type": "greenhouse", "url": "https://gh"}]}))
        self.seen.write_text('["old:1"]')

    def _main(self, *argv):
        # Point jobwatch's own state paths at the temp files too, so a write through
        # either module would show up in the byte comparison below.
        out = io.StringIO()
        with contextlib.redirect_stdout(out), \
                mock.patch.object(jobwatch, "CONFIG_PATH", self.config), \
                mock.patch.object(jobwatch, "SEEN_PATH", self.seen):
            snapshot.main(list(argv), config_path=self.config)
        return out.getvalue()

    def test_snapshot_then_diff_leaves_config_and_seen_alone(self):
        config_bytes, seen_bytes = self.config.read_bytes(), self.seen.read_bytes()
        path = self.dir / "before.json"

        self._main("--type", "fake", "-o", str(path))
        boards = json.loads(path.read_text())["boards"]
        self.assertEqual(set(boards), {"Good", "Bust"})  # --type selected only fake boards
        self.assertEqual(boards["Good"]["jobs"], {"f:1": "Toronto, ON", "f:2": ""})
        self.assertIsNone(boards["Good"]["error"])
        self.assertEqual(boards["Bust"]["error"], "HTTP 503")

        report = self._main("--diff", str(path), str(path))
        self.assertIn("Good: unchanged, 2 jobs, blank 1/2", report)

        self.assertEqual(self.config.read_bytes(), config_bytes)
        self.assertEqual(self.seen.read_bytes(), seen_bytes)

    def test_board_filter_uses_jobwatch_matching(self):
        """--board matches a substring of the name or the URL, as jobwatch does."""
        path = self.dir / "snap.json"
        self._main("--board", "GOOD", "-o", str(path))
        self.assertEqual(set(json.loads(path.read_text())["boards"]), {"Good"})


if __name__ == "__main__":
    unittest.main()
