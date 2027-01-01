"""Tests for `snapshot.py --compare`, which fetches live boards with two versions of the
code and prints the differences (offline).

The comparing is tested with injected fetches; the command, by running it in a small git
repo whose commit and checkout have different adapters.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import snapshot

ACME = {"name": "Acme", "type": "lever", "url": "https://acme"}


def posting(jid, **changes):
    return {"id": jid, "title": "Software Intern", "location": "Toronto, ON",
            "posted": "2027-01-01", "url": f"https://x/{jid}", "company": "Acme", **changes}


def fetches(*rounds):
    """A fetch that gives each of `rounds` in turn: a list of jobs, an error string, or
    (jobs, what was missed). `calls` counts them; one more fetch than listed fails."""
    left = list(rounds)

    def fetch(board):
        fetch.calls += 1
        got = left.pop(0)
        if isinstance(got, str):
            return snapshot.Fetched([], error=got)
        jobs, incomplete = got if isinstance(got, tuple) else (got, None)
        return snapshot.Fetched(jobs, incomplete=incomplete)
    fetch.calls = 0
    return fetch


class TestCompareBoards(unittest.TestCase):
    def report(self, base, checkout, **kw):
        self.base, self.checkout = fetches(*base), fetches(*checkout)
        found = snapshot.compare_boards([ACME], self.base, self.checkout, workers=1)
        return snapshot.compare_lines(found, "origin/main", **kw)

    def test_same_board_is_fetched_once_with_each(self):
        lines = self.report([[posting("1"), posting("2")]], [[posting("2"), posting("1")]])
        self.assertEqual(lines, ["Acme: same, 2 jobs", "",
                                 "1 board(s): 1 same, 0 different, 0 failed with both"])
        self.assertEqual((self.base.calls, self.checkout.calls), (1, 1))

    def test_a_changed_value_is_reported_for_each_key(self):
        for key in ("title", "location", "posted", "url", "company"):
            with self.subTest(key=key):
                old = [posting("1", **{key: "old"})]
                new = [posting("1", **{key: "new"})]
                self.assertEqual(self.report([old, old], [new, new])[:3],
                                 ["Acme: DIFFERENT, 1 -> 1 jobs",
                                  f"  {key} differs in 1 job(s):",
                                  "      1: 'old' -> 'new'"])

    def test_a_job_on_one_side_in_both_fetches_is_a_difference(self):
        old, new = [posting("1"), posting("2")], [posting("1"), posting("3"), posting("4")]
        self.assertEqual(self.report([old, old], [new, new], examples=1), [
            "Acme: DIFFERENT, 2 -> 3 jobs",
            "  1 only in origin/main: 2",
            "  2 only in checkout: 3, ... 1 more",
            "",
            "1 board(s): 0 same, 1 different, 0 failed with both"])

    def test_a_job_posted_between_the_fetches_is_not_a_difference(self):
        one, two = [posting("1")], [posting("1"), posting("2")]
        self.assertEqual(self.report([one, two], [two, two])[:2], [
            "Acme: same, 2 jobs",
            "  note: 1 difference(s) in one fetch but not in another, so not listed"])

    def test_a_repeated_id_does_not_hide_its_other_copy(self):
        old, new = [posting("1")], [posting("1"), posting("1", title="Zoo Intern")]
        self.assertIn("  1 only in checkout: 1 (copy 2)", self.report([old, old], [new, new]))

    def test_a_board_that_fails_on_one_side(self):
        jobs = [posting("1")]
        self.assertEqual(self.report([jobs, jobs], ["HTTP 503", "HTTP 503"]), [
            "Acme: DIFFERENT",
            "  origin/main: 1 jobs",
            "  checkout: fetch failed: HTTP 503",
            "",
            "1 board(s): 0 same, 1 different, 0 failed with both"])

    def test_a_failure_that_passes_is_noted(self):
        jobs = [posting("1")]
        self.assertEqual(self.report([jobs, jobs], ["HTTP 503", jobs])[:2], [
            "Acme: same, 1 jobs", "  note: another fetch failed with checkout: HTTP 503"])

    def test_a_failed_second_fetch_leaves_the_differences_to_a_third(self):
        old, new = [posting("1")], [posting("2")]
        lines = self.report([old, "HTTP 503", old], [new, new, new])
        self.assertEqual(lines[:4], ["Acme: DIFFERENT, 1 -> 1 jobs",
                                     "  1 only in origin/main: 1", "  1 only in checkout: 2",
                                     "  note: another fetch failed with origin/main: HTTP 503"])

    def test_differences_no_second_fetch_could_confirm_are_still_shown(self):
        old, new = [posting("1")], [posting("2")]
        lines = self.report([old, "HTTP 503", "HTTP 503"], [new, new, "HTTP 503"])
        self.assertEqual(lines[:4], [
            "Acme: DIFFERENT, 1 -> 1 jobs",
            "  ! seen in one fetch only: the others failed, so run it again",
            "  1 only in origin/main: 1", "  1 only in checkout: 2"])

    def test_losing_other_jobs_on_every_fetch_is_a_difference(self):
        """No one job is missing twice, but the checkout reads too few each time."""
        one, two, three = posting("1"), posting("2"), posting("3")
        full = [one, two, three]
        self.assertEqual(self.report([full, full], [[one, two], [three]]), [
            "Acme: DIFFERENT, 3 -> 1 jobs",
            "  ! only in origin/main: 1 job(s) in one fetch, 2 in another, none of them the same",
            "  note: 3 difference(s) in one fetch but not in another, so not listed",
            "",
            "1 board(s): 0 same, 1 different, 0 failed with both"])

    def test_later_failures_with_both_do_not_hide_a_difference(self):
        old, new = [posting("1")], [posting("2")]
        lines = self.report([old, "HTTP 429", "HTTP 429"], [new, "HTTP 429", "HTTP 429"])
        self.assertEqual(lines[:4], [
            "Acme: DIFFERENT, 1 -> 1 jobs",
            "  ! seen in one fetch only: the others failed, so run it again",
            "  1 only in origin/main: 1", "  1 only in checkout: 2"])

    def test_the_same_failure_with_both_is_not_called_the_same_board(self):
        """requests names objects by address in some errors, which differ every time."""
        lines = self.report(["<Conn object at 0x7f01>: refused"],
                            ["<Conn object at 0x7f02>: refused"])
        self.assertEqual(lines, [
            "Acme: not compared, fetch failed with both: <Conn object at 0x7f02>: refused",
            "", "1 board(s): 0 same, 0 different, 1 failed with both"])

    def test_different_failures_are_a_difference(self):
        self.assertEqual(self.report(["bad JSON"] * 2, ["site is down"] * 2)[:3], [
            "Acme: DIFFERENT", "  origin/main: fetch failed: bad JSON",
            "  checkout: fetch failed: site is down"])

    def test_what_each_side_missed(self):
        jobs = [posting("1")]
        self.assertEqual(self.report([(jobs, "read 1 of 3")] * 2, [jobs, jobs])[:3], [
            "Acme: DIFFERENT, 1 -> 1 jobs", "  origin/main: incomplete: read 1 of 3",
            "  checkout: read in full"])
        self.assertEqual(self.report([(jobs, "read 1 of 3")], [(jobs, "read 1 of 3")])[0],
                         "Acme: same, 1 jobs  (incomplete with both: read 1 of 3)")

    def test_few_boards_of_one_workday_pod_at_a_time(self):
        """Each side pages with its own threads, so a pod sees both sides' requests."""
        boards = [{"name": str(n), "type": "workday",
                   "url": f"https://t{n}.wd5.myworkdayjobs.com/x"} for n in range(6)]
        lock, now, most = threading.Lock(), set(), []

        def base(board):
            with lock:
                now.add(board["name"])
                most.append(len(now))
            threading.Event().wait(0.01)
            return snapshot.Fetched([])

        def checkout(board):
            with lock:
                now.remove(board["name"])
            return snapshot.Fetched([])

        found = snapshot.compare_boards(boards, base, checkout, workers=6, pod_limit=2)
        self.assertEqual(len(found), 6)
        self.assertEqual(max(most), 2)


ADAPTER = '''"""A stand-in for the Lever adapter."""
from adapters.record import make_job

def fetch_lever(board):
    print("noise on stdout")
    if board["url"] == "https://bust" and {fails}:
        raise RuntimeError("HTTP 503")
    board["report_read"](read=1, total={total})
    title = f"{{board['query'][0]}} {title}"
    return [make_job(board, "lever:x", "1", title=title, location="Toronto",
                     url="https://x/1", company=board["name"])]
'''


class TestCompareCommand(unittest.TestCase):
    """The command itself, in a copy of this repo: a commit, and an uncommitted change."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name) / "repo"
        self.repo.mkdir()
        for path in ROOT.glob("*.py"):
            shutil.copy(path, self.repo)
        shutil.copytree(ROOT / "adapters", self.repo / "adapters",
                        ignore=shutil.ignore_patterns("__pycache__"))
        # A git hook that runs this suite sets GIT_* for the repo it belongs to.
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        self.adapter = self.repo / "adapters" / "lever.py"
        self.adapter.write_text(ADAPTER.format(fails=False, total=3, title="old"))
        self.git("init", "-q")
        self.commit_as_main()
        self.adapter.write_text(ADAPTER.format(fails=True, total=1, title="new"))
        self.state = {
            "config.json": json.dumps({
                "max_workers": 2, "request_delay_scale": 0, "workday_pod_limit": 1,
                "query_terms": ["intern"],
                "boards": [{"name": "Good", "type": "lever", "url": "https://good"},
                           {"name": "Bust", "type": "lever", "url": "https://bust"},
                           {"name": "Other", "type": "nosuch", "url": "https://other"}]}),
            "seen.json": '["old:1"]', "board_history.json": '{"kept": 1}'}
        for name, text in self.state.items():
            (self.repo / name).write_text(text)

    def git(self, *args):
        subprocess.run(["git", *args], cwd=self.repo, env=self.env, check=True,
                       capture_output=True)

    def commit_as_main(self):
        self.git("add", "adapters", *(p.name for p in self.repo.glob("*.py")))
        self.git("-c", "user.name=t", "-c", "user.email=t@example.com",
                 "-c", "commit.gpgsign=false", "commit", "-q", "--no-verify", "-m", "base")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")

    def run_it(self, *args):
        return subprocess.run([sys.executable, str(self.repo / "snapshot.py"), *args],
                              env=self.env, capture_output=True, text=True, timeout=60)

    def test_compares_the_commit_with_the_checkout_and_writes_nothing(self):
        before = {p.name for p in self.repo.iterdir()} | {"__pycache__"}
        done = self.run_it("--compare", "--type", "lever")
        self.assertEqual(done.returncode, 0, done.stderr)
        report = done.stdout.partition("\n\n")[2]
        self.assertEqual(report.splitlines(), [
            "Bust: DIFFERENT",
            "  origin/main: 1 jobs",
            "  checkout: fetch failed: HTTP 503",
            "Good: DIFFERENT, 1 -> 1 jobs",
            "  origin/main: incomplete: read 1 of 3",
            "  checkout: read in full",
            "  title differs in 1 job(s):",
            "      lever:x:1: 'intern old' -> 'intern new'",
            "",
            "2 board(s): 0 same, 2 different, 0 failed with both"])
        for name, text in self.state.items():
            self.assertEqual((self.repo / name).read_text(), text)
        self.assertLessEqual({p.name for p in self.repo.iterdir()}, before)

    def test_takes_another_commit(self):
        self.adapter.write_text(ADAPTER.format(fails=False, total=3, title="old"))
        done = self.run_it("--compare", "HEAD", "--board", "good")
        self.assertIn("\nGood: same, 1 jobs  (incomplete with both: read 1 of 3)\n", done.stdout)

    def test_says_what_is_wrong_with_the_commit(self):
        done = self.run_it("--compare", "nosuch", "--type", "lever")
        self.assertEqual(done.returncode, 1)
        self.assertIn("git rev-parse failed:", done.stderr)

    def test_stops_when_a_version_cannot_start(self):
        fixed = self.adapter.read_text()
        self.adapter.write_text("raise RuntimeError('broken on main')\n")
        self.commit_as_main()
        self.adapter.write_text(fixed)
        done = self.run_it("--compare", "--type", "lever")
        self.assertEqual(done.returncode, 1)
        self.assertIn("broken on main", done.stderr)
        self.assertIn("didn't start", done.stderr)

    def test_stops_when_a_version_breaks_outside_a_fetch(self):
        """fetch_board never raises, but a commit can lack what the worker reads from it."""
        self.adapter.write_text(ADAPTER.format(fails=False, total=3, title="old"))
        code = (self.repo / "jobwatch.py").read_text()
        (self.repo / "jobwatch.py").write_text(code + "\ndel gap_text\n")
        self.commit_as_main()
        (self.repo / "jobwatch.py").write_text(code)
        done = self.run_it("--compare", "--type", "lever")
        self.assertEqual(done.returncode, 1)
        self.assertIn("has no attribute 'gap_text'", done.stderr)
        self.assertIn("fetch_worker.py ended early", done.stderr)


if __name__ == "__main__":
    unittest.main()
