"""Unit tests for jobwatch's filter logic and board plumbing (offline, stdlib only).

`matches()` decides what actually reaches you, and it had no tests. It matters more
than usual now that its title half is split out as `_title_matches()` and handed to
adapters as a prefilter hint: the Workday adapter uses it to skip a per-job location
lookup for titles that can't pass. That shortcut is only sound while the prefilter is
never stricter than the real filter — `test_prefilter_never_stricter_than_matches`
below is the property that pins it.
"""

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import jobwatch
import outages
from adapters import common

# Shaped like the real config: (early-career) AND (tech domain), minus senior roles.
FILTERS = {
    "title_groups": [["intern", "co-op", "new grad"],
                     ["software", "data", "re:\\bML\\b"]],
    "title_none": ["senior", "staff", "manager"],
    "location_any": ["toronto", "remote", "canada"],
    "location_none": ["united states", "india"],
    "location_rescue": ["canada", "ontario"],
}


def job(title, location="Toronto, ON"):
    return {"id": "x:1", "title": title, "location": location,
            "posted": "", "url": "", "company": "Acme"}


class TestTitleMatches(unittest.TestCase):
    def test_all_groups_must_match(self):
        """AND across groups, OR within one."""
        self.assertTrue(jobwatch._title_matches("Software Intern", FILTERS))
        self.assertTrue(jobwatch._title_matches("Data Co-op Student", FILTERS))
        # early-career, but no tech domain
        self.assertFalse(jobwatch._title_matches("Marketing Intern", FILTERS))
        # tech domain, but not early-career
        self.assertFalse(jobwatch._title_matches("Software Developer", FILTERS))

    def test_title_none_rejects(self):
        self.assertFalse(jobwatch._title_matches("Senior Software Intern", FILTERS))
        self.assertFalse(jobwatch._title_matches("Data Intern Manager", FILTERS))

    def test_title_any_used_when_no_groups(self):
        filters = {"title_any": ["intern", "co-op"]}
        self.assertTrue(jobwatch._title_matches("Marketing Intern", filters))
        self.assertFalse(jobwatch._title_matches("Marketing Lead", filters))

    def test_title_groups_wins_over_title_any(self):
        filters = {**FILTERS, "title_any": ["anything"]}
        self.assertTrue(jobwatch._title_matches("Software Intern", filters))

    def test_word_boundary_and_plural_tolerance(self):
        """"intern" matches Internship but not Internal — the whole point of _word_match."""
        self.assertTrue(jobwatch._title_matches("Software Internship", FILTERS))
        self.assertFalse(jobwatch._title_matches("Internal Software Tools", FILTERS))

    def test_regex_keyword(self):
        """A `re:` keyword is a raw, case-sensitive regex."""
        self.assertTrue(jobwatch._title_matches("ML Intern", FILTERS))
        self.assertFalse(jobwatch._title_matches("HTML Intern", FILTERS))

    def test_trailing_roman_numeral_regex(self):
        """The entry-level "…Engineer I" rule has to stay anchored to a trailing
        I, or the bare `\\bI\\b` fires on an initialism like "I&C Engineer" and
        pulls in senior non-early-career roles."""
        filters = {"title_groups": [["intern", "re:\\bI\\b(?=\\s*[(,\u2013\u2014-]|\\s*$)"],
                                    ["software", "systems", "data"]]}
        for title in ("Software Engineer I",
                      "Data Engineer I (Production Support)",
                      "Software Engineer I, Toronto"):
            self.assertTrue(jobwatch._title_matches(title, filters), title)
        self.assertFalse(
            jobwatch._title_matches("I&C Engineer / Control Systems Specialist", filters))

    def test_empty_filters_pass_everything(self):
        self.assertTrue(jobwatch._title_matches("Chief Executive Officer", {}))


class TestMatchesLocation(unittest.TestCase):
    def test_location_any_required(self):
        self.assertTrue(jobwatch.matches(job("Software Intern", "Toronto, ON"), FILTERS))
        self.assertFalse(jobwatch.matches(job("Software Intern", "Berlin, DE"), FILTERS))

    def test_location_none_drops(self):
        self.assertFalse(
            jobwatch.matches(job("Software Intern", "Remote, United States"), FILTERS))

    def test_location_rescue_saves_a_dual_posting(self):
        """"Remote (United States | Canada)" is a Canadian posting too — keep it."""
        self.assertTrue(
            jobwatch.matches(job("Software Intern", "Remote (United States | Canada)"),
                             FILTERS))

    def test_blank_location_is_kept_when_the_title_passes(self):
        """No board data names a place, so location_any can't place it — show it (#88)."""
        for loc in ("", "   ", None):
            with self.subTest(location=loc):
                self.assertTrue(jobwatch.matches(job("Software Intern", loc), FILTERS))

    def test_blank_location_still_needs_a_passing_title(self):
        for title in ("Marketing Manager", "Senior Software Intern"):
            with self.subTest(title=title):
                self.assertFalse(jobwatch.matches(job(title, ""), FILTERS))

    def test_location_matching_is_case_insensitive(self):
        self.assertTrue(jobwatch.matches(job("Software Intern", "TORONTO, ON"), FILTERS))

    def test_keyword_must_not_run_into_a_longer_word(self):
        """Regression: location matching is substring-based, so the two-letter
        province codes used to swallow city names — ", pe" (PEI) matched "East
        Peoria, Illinois" and ", ab" (Alberta) matched "Abu Dhabi". Both let
        foreign postings through: the Peoria one via location_rescue, undoing a
        correct location_none drop."""
        filters = {**FILTERS,
                   "location_any": [", ab", ", pe", "canada"],
                   "location_none": ["illinois"],
                   "location_rescue": [", pe", "canada"]}
        self.assertFalse(
            jobwatch.matches(job("Software Intern", "East Peoria, Illinois"), filters))
        self.assertFalse(
            jobwatch.matches(job("Software Intern", "Abu Dhabi, Abu Dhabi, ae"), filters))
        # the codes still match a real province
        self.assertTrue(
            jobwatch.matches(job("Software Intern", "Charlottetown, PE"), filters))
        self.assertTrue(
            jobwatch.matches(job("Software Intern", "Calgary, AB"), filters))

    def test_punctuation_keyword_still_matches_at_end_of_string(self):
        """A boundary is only required on an alphanumeric edge, so "u.s." — which
        is usually title-final — is not broken by the fix above."""
        filters = {**FILTERS, "location_none": ["u.s."], "location_rescue": []}
        self.assertFalse(
            jobwatch.matches(job("Software Intern", "Toronto, U.S."), filters))

    def test_ambiguous_city_is_dropped_unless_a_province_confirms_it(self):
        """"London" is in location_any for London, Ontario, but a UK posting can
        report a bare "London" with no country. Listing it in location_none makes
        the Canadian one depend on a rescue keyword naming the province."""
        filters = {**FILTERS,
                   "location_any": ["london", "toronto", "canada"],
                   "location_none": ["london"],
                   "location_rescue": ["ontario", ", on", "canada"]}
        self.assertFalse(jobwatch.matches(job("Software Intern", "London"), filters))
        self.assertTrue(
            jobwatch.matches(job("Software Intern", "London, Ontario, Canada"), filters))
        self.assertTrue(jobwatch.matches(job("Software Intern", "London, ON"), filters))


class TestLocationRegexKeywords(unittest.TestCase):
    """A `re:` location keyword is a raw, case-sensitive regex run against the
    location as the adapter returned it. Some Workday tenants write "City ST" with
    no comma, which the `, on` / `, ma` keywords can't see (#85)."""

    PROVINCE = r"re:\b(ON|BC|QC)\s*$"

    def test_location_any_regex_keyword(self):
        filters = {**FILTERS, "location_any": ["toronto", self.PROVINCE]}
        self.assertTrue(jobwatch.matches(job("Software Intern", "North York ON"), filters))

    def test_location_regex_is_case_sensitive_on_original_case(self):
        """The location is not lowercased for a `re:` keyword, and neither is the
        pattern: an uppercase code matches, the same letters in lowercase don't."""
        filters = {**FILTERS, "location_any": [self.PROVINCE]}
        self.assertTrue(jobwatch.matches(job("Software Intern", "North York ON"), filters))
        self.assertFalse(jobwatch.matches(job("Software Intern", "north york on"), filters))

    def test_location_none_regex_keyword(self):
        filters = {**FILTERS, "location_any": ["burlington"],
                   "location_none": [r"re:\b(MA|NY)\s*$"]}
        self.assertFalse(jobwatch.matches(job("Software Intern", "Burlington MA"), filters))
        self.assertTrue(jobwatch.matches(job("Software Intern", "Burlington ON"), filters))

    def test_location_rescue_regex_keyword(self):
        """A `re:` rescue keyword undoes a location_none drop like a plain one does."""
        filters = {**FILTERS, "location_any": ["london"],
                   "location_none": ["london"], "location_rescue": [self.PROVINCE]}
        self.assertTrue(jobwatch.matches(job("Software Intern", "London ON"), filters))
        self.assertFalse(jobwatch.matches(job("Software Intern", "London"), filters))


class TestShippedLocationPatterns(unittest.TestCase):
    """The patterns in config.example.json catch the two Ryan ULC postings from
    #85, read from the file so the test can't drift from what ships."""

    @classmethod
    def setUpClass(cls):
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "config.example.json")
        with open(path) as f:
            cls.filters = json.load(f)["filters"]

    def test_city_province_without_comma_matches(self):
        """Ryan R0020807: "North York ON" named no listed city, and `, on` needs a comma."""
        posting = job("Summer 2027 Intern, Software Engineering", "North York ON")
        self.assertTrue(jobwatch.matches(posting, self.filters))

    def test_city_state_without_comma_is_dropped(self):
        """Ryan R0020810: "Burlington MA" passed on `burlington`, and `, ma` needs a comma.
        The live config lists `burlington` for Burlington, ON; add it here too, or
        location_any drops the posting before location_none is ever tested."""
        filters = {**self.filters,
                   "location_any": self.filters["location_any"] + ["burlington"]}
        posting = job("Summer 2027 Intern, Application Development", "Burlington MA")
        self.assertTrue(jobwatch.matches(job(posting["title"], "Burlington, ON"), filters))
        self.assertFalse(jobwatch.matches(posting, filters))

    def test_canada_country_code_is_not_a_us_state(self):
        """"CA" ends many Canadian locations as a country code, so the US-state
        pattern leaves California to the plain `california` keyword."""
        posting = job("Summer 2027 Intern, Software Engineering", "Toronto, ON, CA")
        self.assertTrue(jobwatch.matches(posting, self.filters))


class TestPrefilterInvariant(unittest.TestCase):
    """The property the Workday shortcut rests on: a title the prefilter rejects can
    never be surfaced, whatever its location. If this fails, an adapter that skipped
    enrichment on a title_ok(...) == False could be hiding a job that should appear."""

    TITLES = ["Software Intern", "Marketing Intern", "Senior Data Co-op", "Data Intern",
              "Software Developer", "ML Intern", "Internal Tools Lead", "New Grad Software"]
    LOCATIONS = ["Toronto, ON", "Berlin, DE", "Remote (United States | Canada)",
                 "Remote, United States", "3 Locations", ""]

    def test_prefilter_never_stricter_than_matches(self):
        for title in self.TITLES:
            if jobwatch._title_matches(title, FILTERS):
                continue
            for loc in self.LOCATIONS:
                with self.subTest(title=title, location=loc):
                    self.assertFalse(jobwatch.matches(job(title, loc), FILTERS))


class TestShortError(unittest.TestCase):
    """The board-status line is the only record of a failure in a redirected run
    (the full text goes to stderr), so it has to stay self-diagnosing."""

    def test_short_error_is_left_alone(self):
        msg = "404 Client Error: Not Found for url: https://boards-api.greenhouse.io/x"
        self.assertEqual(jobwatch._short_error(msg), msg)

    def test_long_error_keeps_head_and_tail(self):
        """A head-only cut rendered every urllib3 failure as the same prefix. The
        host is at the front and the cause is at the back — both have to survive."""
        msg = ("HTTPSConnectionPool(host='careers.capgemini.com', port=443): Max retries "
               "exceeded with url: /services/recruiting/v1/jobs " + "x" * 200 +
               " (Caused by ReadTimeoutError('Read timed out. (read timeout=20)'))")
        out = jobwatch._short_error(msg)
        self.assertLessEqual(len(out), 140)
        self.assertIn("careers.capgemini.com", out)
        self.assertIn("Read timed out", out)

    def test_newlines_are_collapsed(self):
        self.assertEqual(jobwatch._short_error("a\n  b\tc"), "a b c")


class TestSharedSession(unittest.TestCase):
    """The retry policy's *scope* is the load-bearing part: retrying statuses would
    duplicate Workday's 429 backoff and would re-ask a permanently closed board."""

    def test_timeout_is_a_connect_read_pair(self):
        self.assertIsInstance(common.TIMEOUT, tuple)
        connect, read = common.TIMEOUT
        self.assertLess(connect, read)

    def test_retries_transport_but_never_statuses(self):
        retry = common._RETRY
        self.assertEqual(retry.total, 2)
        self.assertEqual(retry.connect, 2)
        self.assertEqual(retry.read, 2)
        self.assertEqual(retry.status, 0)
        self.assertFalse(retry.status_forcelist)
        # allowed_methods=None means "every method", POST included — safe only
        # because every POST in these adapters is a paging query.
        self.assertIsNone(retry.allowed_methods)

    def test_shared_session_refuses_cookies(self):
        """It's shared across boards and threads, so it must not accumulate state."""
        jar = common.HTTP.cookies
        self.assertFalse(jar.get_policy().set_ok(mock.Mock(), mock.Mock()))

    def test_new_session_mounts_retries_on_both_schemes(self):
        sess = common.new_session()
        for scheme in ("https://", "http://"):
            self.assertEqual(sess.adapters[scheme].max_retries, common._RETRY)


class TestSchedule(unittest.TestCase):
    BOARDS = (
        [{"name": f"w5-{i}", "type": "workday", "url": f"https://t{i}.wd5.myworkdayjobs.com/x"}
         for i in range(4)]
        + [{"name": f"w1-{i}", "type": "workday", "url": f"https://t{i}.wd1.myworkdayjobs.com/x"}
           for i in range(3)]
        + [{"name": f"gh-{i}", "type": "greenhouse", "url": "https://x"} for i in range(5)]
        + [{"name": "lulu", "type": "avature", "url": "https://x"}])

    def test_is_a_permutation(self):
        got = jobwatch._schedule(self.BOARDS)
        self.assertCountEqual([b["name"] for b in got], [b["name"] for b in self.BOARDS])

    def test_every_lane_starts_in_the_first_round(self):
        # A slow type at the end of config must not wait behind every other group.
        first = [b["name"] for b in jobwatch._schedule(self.BOARDS)[:4]]
        self.assertEqual(first, ["w5-0", "w1-0", "lulu", "gh-0"])

    def test_pods_are_interleaved(self):
        pods = [jobwatch._lane(b) for b in jobwatch._schedule(self.BOARDS)]
        wd = [p for p in pods if "myworkdayjobs" in p]
        self.assertEqual(wd[:6], ["wd5.myworkdayjobs.com", "wd1.myworkdayjobs.com"] * 3)


CONFIG = {"filters": FILTERS, "query_terms": ["intern"], "resolve_multi_location": True,
          "request_delay_scale": 0.2, "workday_pod_limit": 6}


class TestMakeFetcher(unittest.TestCase):
    """fetch_board is built from a config value, so these tests hand it one directly
    instead of patching module globals."""

    def setUp(self):
        # make_fetcher applies the runtime knobs; restore them after each test.
        for module, attr in ((common, "DELAY_SCALE"), (jobwatch.workday_mod, "POD_LIMIT")):
            patcher = mock.patch.object(module, attr, getattr(module, attr))
            patcher.start()
            self.addCleanup(patcher.stop)

    def _capture(self, board, config=CONFIG):
        """Register a fake adapter that records the board dict it was handed."""
        seen = {}
        with mock.patch.dict(jobwatch.ADAPTERS,
                             {"fake": lambda b: seen.update(b) or []}):
            result = jobwatch.make_fetcher(config)({**board, "type": "fake"})
        self.assertIsNone(result.error)
        return seen

    def test_injects_title_ok_predicate(self):
        got = self._capture({"name": "Acme", "url": "https://x"})
        self.assertTrue(callable(got["title_ok"]))
        self.assertTrue(got["title_ok"]("Software Intern"))
        self.assertFalse(got["title_ok"]("Marketing Manager"))

    def test_injects_query_and_resolve_flag(self):
        got = self._capture({"name": "Acme", "url": "https://x"})
        self.assertEqual(got["query"], ["intern"])
        self.assertTrue(got["resolve_multi_location"])

    def test_optional_knobs_absent_inject_nothing(self):
        got = self._capture({"name": "Acme", "url": "https://x"},
                            {"request_delay_scale": 0, "workday_pod_limit": 1})
        self.assertNotIn("query", got)
        self.assertNotIn("resolve_multi_location", got)
        self.assertTrue(got["title_ok"]("Anything At All"))

    def test_board_overrides_are_preserved(self):
        got = self._capture({"name": "Acme", "url": "https://x", "query": ["phd"],
                             "resolve_multi_location": False})
        self.assertEqual(got["query"], ["phd"])
        self.assertFalse(got["resolve_multi_location"])

    def test_applies_runtime_knobs(self):
        jobwatch.make_fetcher({**CONFIG, "request_delay_scale": 0.7, "workday_pod_limit": 3})
        self.assertEqual(common.DELAY_SCALE, 0.7)
        self.assertEqual(jobwatch.workday_mod.POD_LIMIT, 3)

    def test_missing_required_knob_fails_loud(self):
        with self.assertRaises(KeyError):
            jobwatch.make_fetcher({"filters": FILTERS})

    def test_unknown_type_returns_error_not_raise(self):
        fetch = jobwatch.make_fetcher(CONFIG)
        result = fetch({"name": "Acme", "type": "nope"})
        self.assertEqual(result.jobs, [])
        self.assertIn("no adapter", result.error)

    def test_adapter_exception_becomes_error(self):
        def boom(board):
            raise ValueError("kaboom")

        with mock.patch.dict(jobwatch.ADAPTERS, {"fake": boom}):
            fetch = jobwatch.make_fetcher(CONFIG)
            result = fetch({"name": "Acme", "type": "fake"})
        self.assertEqual(result, jobwatch.BoardResult("Acme", [], "kaboom"))

    def test_boards_fetched_at_the_same_time_get_only_their_own_report(self):
        both_in_flight = threading.Barrier(2, timeout=5)

        def fake(board):
            n = board["n"]
            both_in_flight.wait()  # each has its board dict before either reports
            common.report_read(board, read=n, total=n * 10)
            both_in_flight.wait()
            return [posting(f"f:{n}")]

        with mock.patch.dict(jobwatch.ADAPTERS, {"fake": fake}):
            fetch = jobwatch.make_fetcher(CONFIG)
            boards = [{"name": f"B{n}", "type": "fake", "url": f"https://{n}", "n": n}
                      for n in (1, 2)]
            got = {b["n"]: r for b, r in jobwatch.fetch_boards(boards, fetch, workers=2)}
        self.assertEqual(got[1].shortfall, jobwatch.Shortfall(read=1, total=10))
        self.assertEqual(got[2].shortfall, jobwatch.Shortfall(read=2, total=20))

    def test_report_is_not_shared_through_the_defaults(self):
        got = self._capture({"name": "Acme", "url": "https://x"})
        again = self._capture({"name": "Acme", "url": "https://x"})
        self.assertIsNot(got["report_read"], again["report_read"])

    def test_adapter_called_without_a_report_callable_still_works(self):
        common.report_read({"name": "Acme"}, read=1, total=2)  # no-op, no error

    def test_reports_from_several_searches_add_up(self):
        """A keyword-search adapter reports each search. The board is short when one
        search is, even if another read more than its total."""
        def fake(board):
            common.report_read(board, read=12, total=10)  # postings added mid-read
            common.report_read(board, read=3, total=5)
            return [posting("f:1")]

        with mock.patch.dict(jobwatch.ADAPTERS, {"fake": fake}):
            result = jobwatch.make_fetcher(CONFIG)({"name": "Acme", "type": "fake"})
        self.assertEqual(result.shortfall, jobwatch.Shortfall(read=15, total=15))

    def test_full_reads_from_every_search_report_nothing(self):
        def fake(board):
            common.report_read(board, read=10, total=10)
            common.report_read(board, read=5, total=None)
            return [posting("f:1")]

        with mock.patch.dict(jobwatch.ADAPTERS, {"fake": fake}):
            result = jobwatch.make_fetcher(CONFIG)({"name": "Acme", "type": "fake"})
        self.assertIsNone(result.shortfall)

    def test_a_read_with_no_readable_posting_fails_but_a_filtered_one_does_not(self):
        """Declared postings that all arrived unreadable fail the board. An adapter that
        read them and then filtered every one out (another company's) still succeeds."""
        for unreadable, error in ((3, "declares 3 postings but returned none"), (0, None)):
            def fake(board):
                common.report_read(board, read=3, total=3, unreadable=unreadable)
                return []

            with self.subTest(unreadable=unreadable), \
                    mock.patch.dict(jobwatch.ADAPTERS, {"fake": fake}):
                result = jobwatch.make_fetcher(CONFIG)({"name": "Acme", "type": "fake"})
                self.assertEqual((result.error, result.shortfall), (error, None))

    def test_an_early_stop_is_reported(self):
        def fake(board):
            common.report_read(board, read=14, total=None, stopped_at=2, pages=3)
            return [posting("f:1")]

        with mock.patch.dict(jobwatch.ADAPTERS, {"fake": fake}):
            result = jobwatch.make_fetcher(CONFIG)({"name": "Acme", "type": "fake"})
        self.assertEqual((result.error, result.shortfall),
                         (None, jobwatch.Shortfall(read=14, stopped_at=2, pages=3)))

    def test_an_early_stop_with_no_readable_posting_fails(self):
        """A site that says there's more (pages declared, or more postings to come) but
        sends no posting it can read fails, like one that declares a total."""
        for unreadable, pages, error in (
                (0, 3, "declares 3 pages but returned no postings"),
                (2, None, "says more postings remain but returned none")):
            def fake(board):
                common.report_read(board, read=unreadable, total=None, unreadable=unreadable,
                                   stopped_at=1, pages=pages)
                return []

            with self.subTest(pages=pages), mock.patch.dict(jobwatch.ADAPTERS, {"fake": fake}):
                result = jobwatch.make_fetcher(CONFIG)({"name": "Acme", "type": "fake"})
                self.assertEqual((result.jobs, result.error), ([], error))

    def test_rows_received_but_none_readable_fail_without_a_total(self):
        """With no total, rows that all arrived unreadable (a changed page template)
        fail the board too: nothing was read."""
        def fake(board):
            common.report_read(board, read=3, total=None, unreadable=3)
            return []

        with mock.patch.dict(jobwatch.ADAPTERS, {"fake": fake}):
            result = jobwatch.make_fetcher(CONFIG)({"name": "Acme", "type": "fake"})
        self.assertEqual((result.jobs, result.error),
                         ([], "received 3 postings but could read none"))

    def test_unreadable_rows_on_a_full_read_are_reported_but_not_short(self):
        def fake(board):
            common.report_read(board, read=21, total=21, unreadable=2)
            return [posting("f:1")]

        with mock.patch.dict(jobwatch.ADAPTERS, {"fake": fake}):
            result = jobwatch.make_fetcher(CONFIG)({"name": "Acme", "type": "fake"})
        self.assertEqual(result.shortfall, jobwatch.Shortfall(read=21, total=21, unreadable=2))
        self.assertFalse(result.shortfall.short)

    def test_success_is_a_named_result(self):
        with mock.patch.dict(jobwatch.ADAPTERS, {"fake": lambda b: [posting("a:1")]}):
            result = jobwatch.make_fetcher(CONFIG)({"name": "Acme", "type": "fake"})
        self.assertEqual(result.name, "Acme")
        self.assertEqual([j["id"] for j in result.jobs], ["a:1"])
        self.assertIsNone(result.error)

    def test_a_bad_record_fails_the_board_and_names_the_field(self):
        good = posting("a:1")
        no_url = {k: v for k, v in good.items() if k != "url"}
        for case, record, error in (
                ("missing key", no_url, "bad job record 'a:1': missing field 'url'"),
                ("extra key", {**good, "salary": "1"},
                 "bad job record 'a:1': unknown field 'salary'"),
                ("null value", {**good, "location": None},
                 "bad job record 'a:1': field 'location' is NoneType, not a string"),
                ("number", {**good, "posted": 20261101},
                 "bad job record 'a:1': field 'posted' is int, not a string"),
                ("number as the id", {**good, "id": 7},
                 "bad job record 7: field 'id' is int, not a string"),
                ("empty id", {**good, "id": ""}, "bad job record '': field 'id' is blank"),
                ("whitespace id", {**good, "id": " "}, "bad job record ' ': field 'id' is blank"),
                ("not a dict", "a:1", "bad job record 'a:1': str, not a dict")):
            with self.subTest(case), mock.patch.dict(
                    jobwatch.ADAPTERS, {"fake": lambda b: [posting("a:0"), record]}):
                result = jobwatch.make_fetcher(CONFIG)({"name": "Acme", "type": "fake"})
                self.assertEqual(result, jobwatch.BoardResult("Acme", [], error))

    def test_a_bad_record_leaves_the_other_boards_alone(self):
        def fake(board):
            job = posting(f"{board['name']}:1")
            return [{**job, "id": ""} if board["name"] == "Bad" else job]

        boards = [{"name": n, "type": "fake", "url": f"https://{n}"} for n in ("A", "Bad", "B")]
        with mock.patch.dict(jobwatch.ADAPTERS, {"fake": fake}):
            result = jobwatch.run(boards, jobwatch.make_fetcher(CONFIG), set(), FILTERS, workers=2)
        self.assertEqual(sorted(j["id"] for j in result.new_jobs), ["A:1", "B:1"])
        self.assertEqual(result.failed, [("Bad", "bad job record '': field 'id' is blank")])


def posting(jid, title="Software Intern", location="Toronto, ON", company="Acme"):
    return {"id": jid, "title": title, "location": location,
            "posted": "2026-11-01", "url": f"https://x/{jid}", "company": company}


class TestChooseJobs(unittest.TestCase):
    """The choosing step on its own: scripted fetch results in, RunResult out. No
    fetcher and no thread pool."""

    def _choose(self, *results, seen=(), raw=False):
        pairs = [({"name": r.name}, r) for r in results]
        return jobwatch.choose_jobs(pairs, set(seen), FILTERS, raw=raw)

    def test_only_matches_are_shown_and_marked_seen(self):
        res = self._choose(jobwatch.BoardResult("Acme", [
            posting("a:1"),
            posting("a:2", title="Marketing Manager"),
            posting("a:3", location="Austin, United States")]))
        self.assertEqual([j["id"] for j in res.new_jobs], ["a:1"])
        self.assertEqual(res.seen, {"a:1"})

    def test_seen_job_stays_hidden_and_stays_seen(self):
        res = self._choose(jobwatch.BoardResult("Acme", [posting("a:1"), posting("a:2")]),
                           seen={"a:1", "gone:9"})
        self.assertEqual([j["id"] for j in res.new_jobs], ["a:2"])
        self.assertEqual(res.seen, {"a:1", "a:2", "gone:9"})

    def test_raw_skips_the_filters_but_not_the_seen_check(self):
        res = self._choose(jobwatch.BoardResult("Acme", [
            posting("a:1"), posting("a:2", title="Marketing Manager")]),
            seen={"a:1"}, raw=True)
        self.assertEqual([j["id"] for j in res.new_jobs], ["a:2"])
        self.assertEqual(res.seen, {"a:1"})  # raw marks nothing

    def test_failed_boards_are_listed_by_name(self):
        res = self._choose(jobwatch.BoardResult("Zed", [], "HTTP 500"),
                           jobwatch.BoardResult("Good", [posting("g:1")]),
                           jobwatch.BoardResult("Acme", [], "timeout"))
        self.assertEqual(res.failed, [("Acme", "timeout"), ("Zed", "HTTP 500")])
        self.assertEqual([j["id"] for j in res.new_jobs], ["g:1"])

    def test_short_board_keeps_its_matches_and_is_listed_apart_from_failures(self):
        gap = jobwatch.Shortfall(read=1, total=2)
        res = self._choose(jobwatch.BoardResult("Zed", [posting("z:1")], shortfall=gap),
                           jobwatch.BoardResult("Full", [posting("f:1")]),
                           jobwatch.BoardResult("Bust", [], "HTTP 500"))
        self.assertEqual({j["id"] for j in res.new_jobs}, {"f:1", "z:1"})
        self.assertEqual(res.seen, {"f:1", "z:1"})
        self.assertEqual(res.short, [("Zed", gap)])
        self.assertEqual(res.failed, [("Bust", "HTTP 500")])

    def test_each_shown_job_finds_its_board(self):
        acme, globex = {"name": "Acme", "type": "lever"}, {"name": "Globex", "type": "ashby"}
        res = jobwatch.choose_jobs([
            (acme, jobwatch.BoardResult("Acme", [
                posting("a:1"), posting("a:2", title="Marketing Manager"), posting("a:3")])),
            (globex, jobwatch.BoardResult("Globex", [posting("a:1"), posting("g:1")]))],
            {"a:3"}, FILTERS)
        # Not a:2 (filtered out) or a:3 (seen); a:1 belongs to the board that showed it.
        self.assertEqual(res.boards, {"a:1": acme, "g:1": globex})
        self.assertEqual(set(res.new_jobs[0]), {"id", "title", "location", "posted",
                                                "url", "company"})

    def test_raw_jobs_find_their_board_too(self):
        acme = {"name": "Acme", "type": "lever"}
        res = jobwatch.choose_jobs(
            [(acme, jobwatch.BoardResult("Acme", [posting("a:1", title="Marketing Manager")]))],
            set(), FILTERS, raw=True)
        self.assertEqual(res.boards, {"a:1": acme})


class TestFetchBoards(unittest.TestCase):
    """The fetch step on its own: every board comes back paired with its result."""

    def test_pairs_each_result_with_its_board(self):
        """Two boards can share a name, so the name alone can't say whose result it is.
        The greenhouse board is made to finish last."""
        others_done = threading.Semaphore(0)

        def fetch(board):
            if board["url"] == "https://gh":
                for _ in range(2):
                    others_done.acquire(timeout=5)
            else:
                others_done.release()
            error = "HTTP 500" if board["url"] == "https://bust" else None
            return jobwatch.BoardResult(board["name"], [] if error else [posting(board["url"])],
                                        error)

        boards = [{"name": "Acme", "type": "greenhouse", "url": "https://gh"},
                  {"name": "Acme", "type": "avature", "url": "https://av"},
                  {"name": "Bust", "type": "lever", "url": "https://bust"}]
        got = jobwatch.fetch_boards(boards, fetch, workers=3)
        self.assertEqual(len(got), 3)
        by_url = {b["url"]: r for b, r in got}
        self.assertEqual([j["id"] for j in by_url["https://gh"].jobs], ["https://gh"])
        self.assertEqual([j["id"] for j in by_url["https://av"].jobs], ["https://av"])
        self.assertEqual(by_url["https://bust"].error, "HTTP 500")


class TestRun(unittest.TestCase):
    """run() is fetch + diff against seen + filter. The fetcher is injected, so each
    test scripts what every board "returns" and asserts on the RunResult."""

    def _run(self, responses, seen=(), raw=False, filters=FILTERS):
        """responses: {board name: list of jobs, or an error string}."""
        def fetch(board):
            got = responses[board["name"]]
            if isinstance(got, str):
                return jobwatch.BoardResult(board["name"], [], got)
            return jobwatch.BoardResult(board["name"], got)

        boards = [{"name": n, "type": "greenhouse", "url": "https://x"} for n in responses]
        return jobwatch.run(boards, fetch, set(seen), filters, workers=2, raw=raw)

    def test_new_match_is_shown_and_marked_seen(self):
        res = self._run({"Acme": [posting("a:1")]})
        self.assertEqual([j["id"] for j in res.new_jobs], ["a:1"])
        self.assertEqual(res.seen, {"a:1"})

    def test_already_seen_job_is_not_shown_again(self):
        res = self._run({"Acme": [posting("a:1"), posting("a:2")]}, seen={"a:1"})
        self.assertEqual([j["id"] for j in res.new_jobs], ["a:2"])
        self.assertEqual(res.seen, {"a:1", "a:2"})

    def test_non_match_is_not_marked_seen(self):
        """Loosening a filter later must still surface jobs it used to hide."""
        res = self._run({"Acme": [posting("a:1", title="Marketing Manager")]})
        self.assertEqual(res.new_jobs, [])
        self.assertEqual(res.seen, set())

    def test_location_unknown_job_is_shown_and_marked_seen(self):
        """Shown once, like any match — not again on every run (#88)."""
        res = self._run({"Acme": [posting("a:1", location=""),
                                  posting("a:2", title="Marketing Manager", location="")]})
        self.assertEqual([j["id"] for j in res.new_jobs], ["a:1"])
        self.assertEqual(res.seen, {"a:1"})

    def test_raw_shows_everything_but_marks_nothing_seen(self):
        """--raw is a read-only look: the next normal run must still show matches."""
        jobs = [posting("a:1"), posting("a:2", title="Marketing Manager")]
        res = self._run({"Acme": jobs}, seen={"old"}, raw=True)
        self.assertEqual({j["id"] for j in res.new_jobs}, {"a:1", "a:2"})
        self.assertEqual(res.seen, {"old"})

    def test_raw_still_hides_already_seen(self):
        res = self._run({"Acme": [posting("a:1"), posting("a:2")]}, seen={"a:1"}, raw=True)
        self.assertEqual([j["id"] for j in res.new_jobs], ["a:2"])

    def test_duplicate_id_in_one_run_is_shown_once(self):
        for raw in (False, True):
            with self.subTest(raw=raw):
                res = self._run({"A": [posting("dup")], "B": [posting("dup")]}, raw=raw)
                self.assertEqual(len(res.new_jobs), 1)

    def test_failed_board_is_reported_and_others_still_count(self):
        res = self._run({"Bad": "HTTP 500", "Good": [posting("g:1")]})
        self.assertEqual(res.failed, [("Bad", "HTTP 500")])
        self.assertEqual([j["id"] for j in res.new_jobs], ["g:1"])

    def test_input_seen_is_not_mutated(self):
        seen = {"old"}
        jobwatch.run([{"name": "A", "type": "greenhouse", "url": "https://x"}],
                     lambda b: jobwatch.BoardResult("A", [posting("a:1")]), seen, FILTERS,
                     workers=1)
        self.assertEqual(seen, {"old"})

    def test_new_jobs_sorted_by_company_then_title(self):
        res = self._run({"A": [posting("1", "Software Intern", company="Zed"),
                               posting("2", "Software Co-op", company="Acme"),
                               posting("3", "Data Intern", company="Acme")]})
        self.assertEqual([j["id"] for j in res.new_jobs], ["3", "2", "1"])

    def test_on_board_reports_every_board(self):
        calls = []
        boards = [{"name": n, "type": "greenhouse", "url": "https://x"} for n in "ABC"]
        jobwatch.run(boards, lambda b: jobwatch.BoardResult(b["name"], []), set(), FILTERS,
                     workers=2,
                     on_board=lambda done, total, name, *_: calls.append((done, total, name)))
        self.assertEqual(sorted(c[0] for c in calls), [1, 2, 3])
        self.assertEqual({c[2] for c in calls}, set("ABC"))
        self.assertTrue(all(c[1] == 3 for c in calls))

    def test_interrupt_drops_the_queue_and_does_not_wait(self):
        release, worker_done = threading.Event(), threading.Event()
        fetched = []

        def fetch(board):
            fetched.append(board["name"])
            if len(fetched) == 2:  # in flight when the interrupt lands
                release.wait(timeout=5)
                worker_done.set()
            return jobwatch.BoardResult(board["name"], [])

        def interrupt(*_):
            raise KeyboardInterrupt

        boards = [{"name": n, "type": "greenhouse", "url": "https://x"} for n in "ABCDE"]
        # Only one worker, so anything past the second board can only come off the queue.
        with self.assertRaises(KeyboardInterrupt):
            jobwatch.run(boards, fetch, set(), FILTERS, workers=1, on_board=interrupt)
        self.assertFalse(worker_done.is_set(), "run() waited for the in-flight fetch")
        release.set()
        for t in threading.enumerate():
            if t.name.startswith("jobwatch"):
                t.join(timeout=5)
        self.assertLessEqual(len(fetched), 2)


class TestReportLines(unittest.TestCase):
    """One renderer feeds both stdout (indented) and the saved .out log."""

    def test_lists_each_job(self):
        res = jobwatch.RunResult(new_jobs=[posting("a:1")], failed=[], seen=set())
        lines = jobwatch.report_lines(res)
        self.assertEqual(lines[0], "1 new matching job(s):")
        self.assertIn("1. Software Intern", lines)
        self.assertIn("    Acme — Toronto, ON  (2026-11-01)", lines)
        self.assertIn("    https://x/a:1", lines)

    def test_numbers_each_job_from_one_in_order(self):
        jobs = [posting(f"a:{i}", title=f"Intern {i}") for i in range(1, 12)]
        res = jobwatch.RunResult(new_jobs=jobs, failed=[], seen=set())
        titles = [line for line in jobwatch.report_lines(res) if "Intern" in line]
        self.assertEqual(titles[:2], [" 1. Intern 1", " 2. Intern 2"])
        self.assertEqual(titles[-1], "11. Intern 11")

    def test_blank_location_reads_location_unknown(self):
        for loc in ("", "   ", None):
            with self.subTest(location=loc):
                res = jobwatch.RunResult(new_jobs=[posting("a:1", location=loc)],
                                         failed=[], seen=set())
                self.assertIn("    Acme — [location unknown]  (2026-11-01)",
                              jobwatch.report_lines(res))

    def test_no_jobs(self):
        res = jobwatch.RunResult(new_jobs=[], failed=[], seen=set())
        self.assertEqual(jobwatch.report_lines(res), ["No new matching jobs."])


class TestShortfallShort(unittest.TestCase):
    """A gap of at most 2 postings, under 1% of the declared total, isn't short: Oracle
    declares a posting or two on some boards that it never lists, and one missed
    through churn turns up on the next run."""

    def test_a_tiny_gap_on_a_big_board_is_not_short(self):
        for read, total in ((397, 398), (3412, 3414), (6223, 6224)):
            with self.subTest(read=read, total=total):
                self.assertFalse(jobwatch.Shortfall(read=read, total=total).short)

    def test_a_bigger_gap_or_a_bigger_share_is_short(self):
        for read, total in ((397, 400), (3, 5), (99, 100)):  # 3 missed; 40%; exactly 1%
            with self.subTest(read=read, total=total):
                self.assertTrue(jobwatch.Shortfall(read=read, total=total).short)

    def test_a_page_limit_is_short_whatever_the_gap(self):
        self.assertTrue(jobwatch.Shortfall(read=397, total=398, limit=True).short)

    def test_pages_that_run_out_early_are_short_with_no_total(self):
        self.assertTrue(jobwatch.Shortfall(read=14, stopped_at=2, pages=3).short)
        self.assertTrue(jobwatch.Shortfall(read=50, stopped_at=3).short)

    def test_a_board_with_only_a_tiny_gap_reports_nothing(self):
        def fake(board):
            common.report_read(board, read=397, total=398)
            return [posting("f:1")]

        with mock.patch.dict(jobwatch.ADAPTERS, {"fake": fake}):
            result = jobwatch.make_fetcher(CONFIG)({"name": "Acme", "type": "fake"})
        self.assertEqual((result.error, result.shortfall), (None, None))


class TestGapText(unittest.TestCase):
    def test_a_gap(self):
        self.assertEqual(jobwatch.gap_text(jobwatch.Shortfall(read=18, total=39)),
                         "read 18 of 39")

    def test_unreadable_rows_without_a_gap_claim_none(self):
        self.assertEqual(jobwatch.gap_text(jobwatch.Shortfall(read=21, total=21, unreadable=2)),
                         "all 21 received, 2 couldn't be read")

    def test_unreadable_rows_with_an_ignored_gap_claim_no_full_read(self):
        self.assertEqual(jobwatch.gap_text(jobwatch.Shortfall(read=397, total=398, unreadable=2)),
                         "read 397 of 398, 2 of them unreadable")

    def test_unreadable_rows_without_a_total_claim_no_total(self):
        self.assertEqual(jobwatch.gap_text(jobwatch.Shortfall(read=21, unreadable=2)),
                         "21 received, 2 couldn't be read")

    def test_unplaced_rows_are_named_alone_and_beside_other_problems(self):
        note = "without a readable location or date"
        for shortfall, text in (
                (dict(read=73, total=73, unplaced=1), f"all 73 received, 1 {note}"),
                (dict(read=73, total=73, unreadable=2, unplaced=1),
                 f"all 73 received, 2 couldn't be read, 1 {note}"),
                (dict(read=18, total=39, unplaced=3), f"read 18 of 39, 3 {note}")):
            with self.subTest(shortfall=shortfall):
                self.assertEqual(jobwatch.gap_text(jobwatch.Shortfall(**shortfall)), text)

    def test_a_page_limit_without_a_total(self):
        self.assertEqual(jobwatch.gap_text(jobwatch.Shortfall(read=41, limit=True)),
                         "read 41 of an unknown total, stopped at the page limit")

    def test_pages_that_ran_out_before_the_declared_page_count(self):
        self.assertEqual(jobwatch.gap_text(jobwatch.Shortfall(read=14, stopped_at=2, pages=3)),
                         "read 14 of an unknown total, stopped at page 2 of 3")

    def test_pages_that_ran_out_while_the_site_said_more_remained(self):
        self.assertEqual(jobwatch.gap_text(jobwatch.Shortfall(read=50, stopped_at=3)),
                         "read 50 of an unknown total, stopped at page 3 with more left")

    def test_an_early_stop_with_unreadable_rows_still_names_the_gap(self):
        self.assertEqual(
            jobwatch.gap_text(jobwatch.Shortfall(read=14, unreadable=1, stopped_at=2, pages=3)),
            "read 14 of an unknown total, 1 of them unreadable, stopped at page 2 of 3")


class MainCase(unittest.TestCase):
    """A whole run through main(): what reaches stdout and the saved log. The config,
    the state files and output folder are temp files; the boards use a fake adapter."""

    REPORTS = {  # board name: what its adapter reports, if anything
        "Est": dict(read=18947, total=39393, estimate=True),
        "Unknown": dict(read=2000, total=None, limit=True),
        "Odd": dict(read=21, total=23, unreadable=2),
        "Zed": dict(read=21, total=21, unreadable=2),
    }

    def setUp(self):
        for module, attr in ((common, "DELAY_SCALE"), (jobwatch.workday_mod, "POD_LIMIT")):
            patcher = mock.patch.object(module, attr, getattr(module, attr))
            patcher.start()
            self.addCleanup(patcher.stop)

        def fake(board):
            if board["name"] == "Bust":
                raise RuntimeError("HTTP 503")
            if board["name"] in self.REPORTS:
                common.report_read(board, **self.REPORTS[board["name"]])
            return [posting(f"{board['name']}:1", company=board["name"])]

        patcher = mock.patch.dict(jobwatch.ADAPTERS, {"fake": fake})
        patcher.start()
        self.addCleanup(patcher.stop)

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.seen = self.dir / "seen.json"
        self.seen.write_text("[]")
        self.history = self.dir / "board_history.json"
        self.out_dir = self.dir / "output" / "jobwatch"

    def _main(self, names, args=(), **settings):
        config = self.dir / "config.json"
        config.write_text(json.dumps({
            "max_workers": 2, "request_delay_scale": 0, "workday_pod_limit": 1,
            "boards": [{"name": n, "type": "fake", "url": f"https://{n}"} for n in names],
            **settings}))
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr), \
                mock.patch.object(sys, "argv", ["jobwatch.py", *args]), \
                mock.patch.object(jobwatch, "HERE", self.dir), \
                mock.patch.object(jobwatch, "CONFIG_PATH", config), \
                mock.patch.object(jobwatch, "SEEN_PATH", self.seen), \
                mock.patch.object(jobwatch, "HISTORY_PATH", self.history), \
                mock.patch.object(jobwatch, "OUTPUT_DIR", self.out_dir):
            jobwatch.main()
        self.assertEqual(stderr.getvalue(), "")
        [log] = self.out_dir.iterdir()
        text = log.read_text()
        log.unlink()  # so a test can run main() again
        return stdout.getvalue(), text


class TestMain(MainCase):
    SHORT = ["4 board(s) came back incomplete:",
             "  ~ Est: read 18,947 of about 39,393",
             "  ~ Odd: read 21 of 23, 2 of them unreadable",
             "  ~ Unknown: read 2,000 of an unknown total, stopped at the page limit",
             "  ~ Zed: all 21 received, 2 couldn't be read"]

    def test_new_problems_are_listed_on_stdout_and_in_the_log(self):
        stdout, log = self._main(["Full", "Est", "Unknown", "Odd", "Zed", "Bust"])
        self.assertIn("\n".join([
            "",
            "  1 newly failed:",
            "    ! Bust: HTTP 503",
            "  4 newly incomplete:",
            *(f"  {line}" for line in self.SHORT[1:]),
            ""]), stdout)
        self.assertIn("\n".join(["", *self.SHORT, ""]), log)
        self.assertNotIn("~ Full", stdout + log)
        self.assertNotIn("~ Bust", stdout + log)  # failed, so not short
        self.assertIn("  ! Bust: HTTP 503", log)

    def test_repeats_collapse_on_stdout_but_not_in_the_log(self):
        names = ["Est", "Odd", "Bust"]
        self._main(names)
        stdout, log = self._main(names)
        today = date.today()
        self.assertEqual(self._summary(stdout), [
            f"  1 still failing: 1 fake (since {today:%b} {today.day})",
            "  2 still incomplete"])
        self.assertIn("1 board(s) failed:\n  ! Bust: HTTP 503\n", log)
        self.assertIn("\n".join(["2 board(s) came back incomplete:", *self.SHORT[1:3], ""]), log)

    def test_a_partial_run_keeps_the_other_boards_history(self):
        names = ["Est", "Bust"]
        self._main(names)
        before = json.loads(self.history.read_text())
        stdout, _ = self._main(names, ["--board", "Est"])
        self.assertEqual(self._summary(stdout), ["  1 still incomplete"])
        self.assertEqual(json.loads(self.history.read_text()), before)

    def test_a_raw_run_never_writes_the_history(self):
        stdout, _ = self._main(["Bust"], ["--raw"])
        self.assertIn("  1 newly failed:", stdout)
        self.assertFalse(self.history.exists())
        self._main(["Bust", "Est"])
        before = self.history.read_text()
        stdout, _ = self._main(["Est"], ["--raw"])  # Bust is out of the config
        self.assertEqual(self._summary(stdout), ["  1 still incomplete"])
        self.assertEqual(self.history.read_text(), before)

    def _summary(self, stdout):
        """The lines between the progress lines and the new-matches block."""
        return stdout.split("\n\n")[1].splitlines()

    def test_matches_on_a_short_board_are_shown_and_marked_seen(self):
        stdout, _ = self._main(["Full", "Est"])
        self.assertIn("2 new matching job(s):", stdout)
        self.assertEqual(json.loads(self.seen.read_text()), ["Est:1", "Full:1"])

    def test_full_reads_print_what_they_did_before(self):
        stdout, log = self._main(["Full", "Bust"])
        self.assertEqual(stdout.splitlines()[-11:-1], [
            "",
            "  1 newly failed:",
            "    ! Bust: HTTP 503",
            "",
            "  1 new matching job(s):",
            "",
            "  1. Software Intern",
            "      Full — Toronto, ON  (2026-11-01)",
            "      https://x/Full:1",
            ""])
        self.assertEqual(log.splitlines()[1:], [
            "",
            "1 board(s) failed:",
            "  ! Bust: HTTP 503",
            "",
            "1 new matching job(s):",
            "",
            "1. Software Intern",
            "    Full — Toronto, ON  (2026-11-01)",
            "    https://x/Full:1",
            ""])


class TestOutageLines(unittest.TestCase):
    """The summary's wording, from the example in #175."""

    TODAY = date(2027, 1, 5)
    NONE = dict(newly_failed=[], still_failing=[], long_failing=[], newly_short=[],
                still_short=0)

    def _lines(self, **changes):
        return jobwatch.outage_lines(outages.Changes(**{**self.NONE, **changes}), self.TODAY)

    def test_every_block_in_order(self):
        self.assertEqual(self._lines(
            newly_failed=[("Example A", "429 Client Error"), ("Example B", "timed out")],
            still_failing=[("icims", 21, date(2026, 12, 17)), ("phenom", 9, date(2027, 1, 3))],
            long_failing=["Example C", "Example D"],
            newly_short=[("Example E", jobwatch.Shortfall(read=636, total=641))],
            still_short=8), [
            "2 newly failed:",
            "  ! Example A: 429 Client Error",
            "  ! Example B: timed out",
            "30 still failing: 21 icims (since Dec 17, 2026), 9 phenom (since Jan 3)",
            "Failing 14+ days, check the URL: Example C, Example D",
            "1 newly incomplete:",
            "  ~ Example E: read 636 of 641",
            "8 still incomplete"])

    def test_nothing_to_say(self):
        self.assertEqual(self._lines(), [])

    def test_a_long_error_is_shortened(self):
        [_, line] = self._lines(newly_failed=[("A", "host " + "x" * 500 + " timed out")])
        self.assertLess(len(line), 160)
        self.assertTrue(line.startswith("  ! A: host x") and line.endswith("x timed out"))


class TestInboxPrompt(MainCase):
    """The inbox prompt at the end of a run: typed answers in, files and stdout out. The
    program that opens a preview is a mock."""

    def setUp(self):
        super().setUp()
        self.inbox = self.dir / "inbox"
        self.inbox.mkdir()
        self.previews = self.dir / "output" / "preview"
        self.fetched = []  # each description lookup's company, in order

    def _describe(self, job, board):
        self.fetched.append(job["company"])
        return f"About {job['company']}."

    def _prompt(self, *answers, returncode=0, **settings):
        """Run with matches A, B and C, type `answers`, and return stdout and the log."""
        self.seen.write_text("[]")  # a second run in one test starts afresh
        shutil.rmtree(self.out_dir, ignore_errors=True)
        done = subprocess.CompletedProcess([], returncode)
        with mock.patch.object(sys, "stdin", mock.Mock(isatty=lambda: True)), \
                mock.patch("builtins.input", side_effect=answers) as self.input, \
                mock.patch("subprocess.run", return_value=done) as self.run_, \
                mock.patch.object(jobwatch, "PREVIEW_DIR", self.previews), \
                mock.patch.object(jobwatch, "adapter_hook",
                                  lambda kind, name: self._describe):
            result = self._main(["A", "B", "C"], inbox_dir=str(self.inbox), **settings)
        self.assertEqual(self.input.call_count, len(answers))
        return result

    def _picked(self):
        return sorted(p.name for p in self.inbox.iterdir())

    def test_previews_then_a_pick_that_reuses_a_description(self):
        self._prompt("p 1-2", "P 2", "2 3", preview_command="view -n")
        self.assertIn("p 1 3", self.input.call_args.args[0])
        self.assertEqual(self._picked(), ["B-Software.md", "C-Software.md"])
        self.assertIn("About B.", (self.inbox / "B-Software.md").read_text("utf-8"))
        self.assertEqual(self.fetched, ["A", "B", "C"])
        opened = [call.args[0] for call in self.run_.call_args_list]
        self.assertEqual([args[:-1] for args in opened], [["view", "-n"]] * 2)
        self.assertEqual({args[-1] for args in opened},
                         {str(p) for p in self.previews.iterdir()})
        self.assertIn("About A.", Path(opened[0][-1]).read_text("utf-8"))
        self.assertNotIn("About A.", Path(opened[1][-1]).read_text("utf-8"))

    def test_a_previewed_match_isnt_picked(self):
        for last in ("", EOFError()):
            with self.subTest(last=last):
                stdout, log = self._prompt("p all", last)
                self.assertEqual(self.fetched, ["A", "B", "C"])  # it was previewed
                self.fetched.clear()
                self.assertEqual(self._picked(), [])
                self.assertIn("Nothing added to the inbox.", stdout)
                self.assertTrue(log.endswith("\nNothing added to the inbox.\n"))

    def test_ctrl_c_after_a_preview_ends_the_run(self):
        with self.assertRaises(KeyboardInterrupt):
            self._prompt("p 1", KeyboardInterrupt())
        self.assertEqual(len(list(self.previews.iterdir())), 1)
        self.assertEqual(self._picked(), [])

    def test_a_bad_preview_says_why_and_asks_again(self):
        for answer, why in [("p 4", "'4' is outside 1-3"), ("p", "like p 1 3 5-7")]:
            with self.subTest(answer=answer):
                stdout, _ = self._prompt(answer, "")
                self.assertIn(why, stdout)
                self.assertIn("Nothing was previewed; try again.", stdout)
                self.assertFalse(self.previews.exists())

    def test_without_a_preview_command_the_path_is_printed(self):
        stdout, _ = self._prompt("p 1", "1")
        [path] = self.previews.iterdir()
        self.assertIn(str(path), stdout)
        self.run_.assert_not_called()
        self.assertEqual(self._picked(), ["A-Software.md"])

    def test_a_failing_preview_command_prints_the_path_and_carries_on(self):
        stdout, _ = self._prompt("p 1", "1", preview_command="view", returncode=3)
        [path] = self.previews.iterdir()
        self.assertIn(str(path), stdout)
        self.assertIn("preview_command failed: it exited with status 3", stdout)
        self.assertEqual(self._picked(), ["A-Software.md"])


if __name__ == "__main__":
    unittest.main()
