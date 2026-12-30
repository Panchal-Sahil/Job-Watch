"""Unit tests for the ATS adapters, with HTTP mocked (offline, stdlib only).

Each adapter derives a JSON endpoint from its board dict, fetches (often paging),
and normalizes rows into the six-key contract dict. These tests patch each
adapter module's `requests` with a `FakeRequests` (see tests/fakehttp.py) that
scripts responses by (method, url-substring), and assert:

  * the normalized output — id format, parsed title/location/url/posted;
  * the six-key contract (every dict has exactly the required keys, stable id);
  * paging *termination* — a 2-page scenario that sets the adapter's own total
    field, so the loop must page once and then stop (the class of bug that hid
    in successfactors: a mishandled past-the-end page).

`time.sleep` is no-opped so the polite inter-page delays don't slow the suite.
"""

import json
import os
import sys
import tempfile
import unittest
from html import escape
from unittest import mock
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from adapters import (adp, ashby, avature, bamboohr, common, dayforce, eightfold, gem,
                      greenhouse, icims, jazzhr, jobvite, lever, oracle, phenom, pinpoint,
                      radancy, recruitee, ripplematch, rippling, smartrecruiters, successfactors,
                      taleo, teamtailor, ukg, workable, workday, yello,
                      zohorecruit)
import inbox
import jobwatch
from tests import fakehttp, faults
from tests.fakehttp import FakeRequests, jresp

REQUIRED_KEYS = {"id", "title", "location", "posted", "url", "company"}


class AdapterTestCase(unittest.TestCase):
    """Base: patch an adapter module's `requests`, no-op sleep, assert the contract."""

    def run_adapter(self, module, fetch, board, rules, default=None):
        with fakehttp.offline(module, rules, default) as fake:
            jobs = fetch(board)
        return jobs, fake

    def assert_contract(self, jobs):
        self.assertTrue(jobs, "adapter returned no jobs")
        for j in jobs:
            self.assertEqual(set(j), REQUIRED_KEYS,
                             f"job dict keys {set(j)} != contract {REQUIRED_KEYS}")
            self.assertTrue(j["id"], "job id must be non-empty (it's the dedup key)")


def job_posting_page(description):
    """A job page whose ld+json JobPosting has `description` (HTML)."""
    data = {"@context": "https://schema.org", "@type": "JobPosting",
            "title": "Data Intern", "description": description}
    return f'<html><script type="application/ld+json">{json.dumps(data)}</script></html>'


class JobPageDescribeCase:
    """Mixin: the inbox's description hook, for a type whose job pages carry a
    schema.org JobPosting: the hook reads the job's own page through
    common.page_description. A test class mixes it into unittest.TestCase and sets
    MODULE, BOARD and JOB_URL (a job page on that board)."""

    def job(self, url=None):
        return {"id": "x:1", "title": "Data Intern", "location": "Toronto", "posted": "",
                "url": url or self.JOB_URL, "company": "Acme"}

    def describe(self, job, rules):
        with fakehttp.offline(common, rules) as fake:
            return self.MODULE.describe(job, self.BOARD), fake

    def test_description_from_the_job_page(self):
        page = job_posting_page("<p>Build things &amp; ship.</p><ul><li>Python</li></ul>")
        text, fake = self.describe(self.job(), [("GET", self.JOB_URL, jresp(text=page))])
        self.assertEqual(text, "Build things & ship.\n\n- Python")
        self.assertEqual([c[1] for c in fake.calls], [self.JOB_URL])

    def test_failing_page_raises(self):
        """The inbox step treats a raised error as "not fetched"."""
        with self.assertRaises(RuntimeError):  # FakeResponse.raise_for_status
            self.describe(self.job(), [("GET", self.JOB_URL, jresp(status=404))])

    def test_job_with_the_board_url_is_blank_without_a_request(self):
        """make_job gives a posting with no link of its own the board's URL: that page
        is the listing, not the job's."""
        text, fake = self.describe(self.job(self.BOARD["url"]), [])
        self.assertEqual((text, fake.calls), ("", []))


class MarkupDescribeCase:
    """Mixin: the inbox's description hook, for a type that reads the job's own page
    (common.job_page_html) its own way. A test class mixes it into unittest.TestCase
    and sets MODULE, BOARD and JOB_URL (a job page on that board); its own tests feed
    canned pages through `describe`."""

    def job(self, url=None):
        return {"id": "x:1", "title": "Data Intern", "location": "Toronto", "posted": "",
                "url": url or self.JOB_URL, "company": "Acme"}

    def describe(self, page, job=None):
        """(text, requested urls) for `job` (default: one on JOB_URL) when its page is
        `page`: HTML text, or a FakeResponse."""
        page = page if isinstance(page, fakehttp.FakeResponse) else jresp(text=page)
        job = job or self.job()
        with fakehttp.offline(common, [("GET", job["url"], page)]) as fake:
            return self.MODULE.describe(job, self.BOARD), [c[1] for c in fake.calls]

    def test_failing_page_raises(self):
        """The inbox step treats a raised error as "not fetched"."""
        with self.assertRaises(RuntimeError):  # FakeResponse.raise_for_status
            self.describe(jresp(status=404))

    def test_job_with_the_board_url_is_blank_without_a_request(self):
        """make_job gives a posting with no link of its own the board's URL: that page
        is the listing, not the job's."""
        with fakehttp.offline(common, []) as fake:
            text = self.MODULE.describe(self.job(self.BOARD["url"]), self.BOARD)
        self.assertEqual((text, fake.calls), ("", []))


class ApiDescribeCase(AdapterTestCase):
    """Base for a description hook that reads a per-job API: the job is built by the
    adapter's own fetcher, then described offline."""

    def describe(self, module, job, board, rules):
        with fakehttp.offline(module, rules) as fake:
            return module.describe(job, board), fake


class TestDescribeHooks(unittest.TestCase):
    def test_the_inbox_step_finds_each_types_hook(self):
        """jobwatch.describe_job looks a type's hook up with adapter_hook."""
        from adapters import adapter_hook
        for kind in ["workday", "recruitee", "phenom", "radancy", "lever", "ashby",
                     "eightfold", "jazzhr", "successfactors", "greenhouse", "oracle",
                     "smartrecruiters", "bamboohr", "workable", "adp", "rippling", "taleo",
                     "ukg", "yello", "dayforce", "jobvite", "avature", "zohorecruit",
                     "pinpoint", "teamtailor", "gem", "ripplematch"]:
            with self.subTest(kind=kind):
                self.assertIsNotNone(adapter_hook(kind, "describe"))


class TestGem(AdapterTestCase):
    def test_normalizes(self):
        payload = [{"data": {
            "oatsExternalJobPostings": {"jobPostings": [{
                "id": "int-1", "extId": "ext-1", "title": "Software Intern",
                "locations": [{"name": "Toronto, ON"}],
            }]},
            "jobBoardExternal": {"teamDisplayName": "Acme Corp"},
        }}]
        jobs, _ = self.run_adapter(
            gem, gem.fetch_gem,
            {"url": "https://jobs.gem.com/acme"},
            [("POST", "jobs.gem.com/api/public/graphql/batch",
              jresp(payload=payload))])
        self.assert_contract(jobs)
        j = jobs[0]
        self.assertEqual(j["id"], "gem:acme:ext-1")
        self.assertEqual(j["title"], "Software Intern")
        self.assertEqual(j["location"], "Toronto, ON")
        self.assertEqual(j["company"], "Acme Corp")
        self.assertEqual(j["url"], "https://jobs.gem.com/acme/ext-1")

    def test_multi_location(self):
        payload = [{"data": {
            "oatsExternalJobPostings": {"jobPostings": [{
                "id": "int-2", "extId": "ext-2", "title": "Designer",
                "locations": [{"name": "NYC"}, {"name": "Remote"}],
            }]},
            "jobBoardExternal": {"teamDisplayName": "Acme"},
        }}]
        jobs, _ = self.run_adapter(
            gem, gem.fetch_gem,
            {"url": "https://jobs.gem.com/acme"},
            [("POST", "jobs.gem.com/api/public/graphql/batch",
              jresp(payload=payload))])
        self.assert_contract(jobs)
        self.assertEqual(jobs[0]["location"], "NYC ; Remote")

    def test_fallback_company(self):
        payload = [{"data": {
            "oatsExternalJobPostings": {"jobPostings": [{
                "id": "int-3", "extId": "ext-3", "title": "PM",
                "locations": [],
            }]},
            "jobBoardExternal": None,
        }}]
        jobs, _ = self.run_adapter(
            gem, gem.fetch_gem,
            {"url": "https://jobs.gem.com/acme"},
            [("POST", "jobs.gem.com/api/public/graphql/batch",
              jresp(payload=payload))])
        self.assert_contract(jobs)
        self.assertEqual(jobs[0]["company"], "acme")
        self.assertEqual(jobs[0]["location"], "")


class TestGemDescribe(ApiDescribeCase):
    """The description comes from the posting's GraphQL detail query, whose parts the
    page shows in order: intro, description, compensation, outro (Rootly, Index
    Exchange and Axonify, 2026-12-21)."""

    BOARD = {"url": "https://jobs.gem.com/acme"}
    API = "jobs.gem.com/api/public/graphql/batch"

    def job(self, board=None, ext_id="ext-1"):
        listed = {"id": None if ext_id is None else "int-1", "extId": ext_id,
                  "title": "Data Intern", "locations": [{"name": "Toronto"}]}
        payload = [{"data": {"oatsExternalJobPostings": {"jobPostings": [listed]},
                             "jobBoardExternal": {"teamDisplayName": "Acme"}}}]
        [job], _ = self.run_adapter(gem, gem.fetch_gem, board or self.BOARD,
                                    [("POST", self.API, jresp(payload=payload))])
        return job

    @staticmethod
    def detail(posting):
        return jresp(payload=[{"data": {"oatsExternalJobPosting": posting}}])

    def test_parts_in_page_order(self):
        posting = {"descriptionHtml": "<p>Ship &amp; learn.</p><ul><li>Python</li></ul>",
                   "jobPostSectionHtml": {"introHtml": "<p>We build.</p>",
                                          "outroHtml": "<p>Equal opportunity.</p>"},
                   "compensationHtml": "<p>$30/hr</p>"}
        text, fake = self.describe(gem, self.job(), self.BOARD,
                                   [("POST", self.API, self.detail(posting))])
        self.assertEqual(text, "We build.\n\nShip & learn.\n\n- Python\n\n$30/hr\n\n"
                               "Equal opportunity.")
        [(method, _, kw)] = fake.calls
        self.assertEqual(method, "POST")
        self.assertEqual(kw["json"][0]["variables"], {"boardId": "acme", "extId": "ext-1"})

    def test_missing_parts_are_left_out(self):
        posting = {"descriptionHtml": "<p>Ship.</p>", "jobPostSectionHtml": None,
                   "compensationHtml": None}
        text, _ = self.describe(gem, self.job(), self.BOARD,
                                [("POST", self.API, self.detail(posting))])
        self.assertEqual(text, "Ship.")

    def test_pinned_board_slug(self):
        board = {"url": "https://careers.acme.com/jobs", "company": "acme"}
        text, fake = self.describe(gem, self.job(board), board, [
            ("POST", self.API, self.detail({"descriptionHtml": "<p>Ship.</p>"}))])
        self.assertEqual(text, "Ship.")
        self.assertEqual(fake.calls[0][2]["json"][0]["variables"],
                         {"boardId": "acme", "extId": "ext-1"})

    def test_posting_gone_is_blank(self):
        """A posting taken down answers a null posting, not an error."""
        text, _ = self.describe(gem, self.job(), self.BOARD,
                                [("POST", self.API, self.detail(None))])
        self.assertEqual(text, "")

    def test_failing_response_raises(self):
        with self.assertRaises(RuntimeError):  # FakeResponse.raise_for_status
            self.describe(gem, self.job(), self.BOARD,
                          [("POST", self.API, jresp(status=500))])

    def test_posting_with_no_id_is_blank_without_a_request(self):
        job = self.job(ext_id=None)
        self.assertEqual(job["id"], "gem:acme:Data Intern|Toronto")
        text, fake = self.describe(gem, job, self.BOARD, [])
        self.assertEqual((text, fake.calls), ("", []))


class TestGreenhouse(AdapterTestCase):
    def test_normalizes_and_derives_token(self):
        payload = {"jobs": [{
            "id": 123, "title": "  Software Intern  ",
            "location": {"name": "Toronto, ON"},
            "updated_at": "2026-01-15T10:00:00Z",
            "absolute_url": "https://job-boards.greenhouse.io/acme/jobs/123",
        }]}
        jobs, fake = self.run_adapter(
            greenhouse, greenhouse.fetch_greenhouse,
            {"name": "Acme", "url": "https://job-boards.greenhouse.io/acme"},
            [("GET", "boards-api.greenhouse.io/v1/boards/acme/jobs", jresp(payload=payload))])
        self.assert_contract(jobs)
        self.assertEqual(len(jobs), 1)
        j = jobs[0]
        self.assertEqual(j["id"], "gh:acme:123")
        self.assertEqual(j["title"], "Software Intern")
        self.assertEqual(j["location"], "Toronto, ON")
        self.assertEqual(j["posted"], "2026-01-15")
        self.assertEqual(j["url"], "https://job-boards.greenhouse.io/acme/jobs/123")
        self.assertEqual(j["company"], "Acme")

    def test_null_location_and_title_do_not_sink_the_board(self):
        # Later's live API sends "location": {"name": null} on some postings; the
        # board must still come back whole, with the null fields as "".
        payload = {"jobs": [
            {"id": 1, "title": "Data Intern", "location": {"name": None},
             "updated_at": "2026-01-15T10:00:00Z",
             "absolute_url": "https://job-boards.greenhouse.io/acme/jobs/1"},
            {"id": 2, "title": None, "location": {"name": "Remote"},
             "updated_at": "2026-01-16T10:00:00Z",
             "absolute_url": "https://job-boards.greenhouse.io/acme/jobs/2"},
            {"id": 3, "title": "Software Intern", "location": {"name": "Toronto, ON"},
             "updated_at": "2026-01-17T10:00:00Z",
             "absolute_url": "https://job-boards.greenhouse.io/acme/jobs/3"},
        ]}
        jobs, _ = self.run_adapter(
            greenhouse, greenhouse.fetch_greenhouse,
            {"name": "Acme", "url": "https://job-boards.greenhouse.io/acme"},
            # Job 1's blank location sends the adapter to its detail for offices.
            [("GET", "boards-api.greenhouse.io/v1/boards/acme/jobs/1",
              jresp(payload={"id": 1, "offices": []})),
             ("GET", "boards-api.greenhouse.io/v1/boards/acme/jobs", jresp(payload=payload))])
        self.assert_contract(jobs)
        self.assertEqual([j["id"] for j in jobs], ["gh:acme:1", "gh:acme:2", "gh:acme:3"])
        self.assertEqual([j["location"] for j in jobs], ["", "Remote", "Toronto, ON"])
        self.assertEqual([j["title"] for j in jobs], ["Data Intern", "", "Software Intern"])

    BOARD = {"name": "Later", "url": "https://job-boards.greenhouse.io/later"}
    LIST = "boards-api.greenhouse.io/v1/boards/later/jobs"

    @staticmethod
    def _posting(job_id, location, title="Data Intern"):
        return {"id": job_id, "title": title, "location": {"name": location},
                "updated_at": "2026-12-14T10:00:00Z",
                "absolute_url": f"https://job-boards.greenhouse.io/later/jobs/{job_id}"}

    def _detail_calls(self, fake):
        return [url for _, url, _ in fake.calls if "/jobs/" in url]

    def test_blank_location_recovered_from_detail_offices(self):
        # Later 8966841002 (live 2026-12-14): list location.name is null, but the
        # job detail lists two offices.
        payload = {"jobs": [self._posting(8966841002, None)]}
        detail = {"id": 8966841002, "location": {"name": None}, "offices": [
            {"id": 1, "name": "Boston, Massachusetts, United States"},
            {"id": 2, "name": "New York, United States (Remote)"}]}
        jobs, _ = self.run_adapter(
            greenhouse, greenhouse.fetch_greenhouse, self.BOARD,
            [("GET", f"{self.LIST}/8966841002", jresp(payload=detail)),
             ("GET", self.LIST, jresp(payload=payload))])
        self.assert_contract(jobs)
        self.assertEqual(jobs[0]["location"],
                         "Boston, Massachusetts, United States; "
                         "New York, United States (Remote)")

    def test_empty_offices_stays_blank(self):
        # Later 8792586002 / 8534752002: null location and no offices either.
        payload = {"jobs": [self._posting(8792586002, None)]}
        detail = {"id": 8792586002, "location": {"name": None}, "offices": []}
        jobs, fake = self.run_adapter(
            greenhouse, greenhouse.fetch_greenhouse, self.BOARD,
            [("GET", f"{self.LIST}/8792586002", jresp(payload=detail)),
             ("GET", self.LIST, jresp(payload=payload))])
        self.assert_contract(jobs)
        self.assertEqual(jobs[0]["location"], "")
        self.assertEqual(len(self._detail_calls(fake)), 1)

    def test_non_blank_location_makes_no_detail_request(self):
        payload = {"jobs": [self._posting(10, "Toronto, ON"),
                            self._posting(11, "  Remote  ")]}
        jobs, fake = self.run_adapter(
            greenhouse, greenhouse.fetch_greenhouse, self.BOARD,
            [("GET", f"{self.LIST}", lambda url, **kw: jresp(payload=payload)
              if url.endswith("/jobs") else jresp(status=500))])
        self.assert_contract(jobs)
        self.assertEqual([j["location"] for j in jobs], ["Toronto, ON", "Remote"])
        self.assertEqual(self._detail_calls(fake), [])

    def test_title_ok_rejection_skips_detail_request(self):
        payload = {"jobs": [self._posting(20, None, title="Senior Director"),
                            self._posting(21, "", title="Data Intern")]}
        detail = {"offices": [{"name": "Remote"}]}
        board = {**self.BOARD, "title_ok": lambda t: "Intern" in t}
        jobs, fake = self.run_adapter(
            greenhouse, greenhouse.fetch_greenhouse, board,
            [("GET", f"{self.LIST}/2", jresp(payload=detail)),
             ("GET", self.LIST, jresp(payload=payload))])
        self.assert_contract(jobs)
        self.assertEqual([j["location"] for j in jobs], ["", "Remote"])
        self.assertEqual(self._detail_calls(fake), [
            "https://boards-api.greenhouse.io/v1/boards/later/jobs/21"])

    def test_failing_detail_leaves_blank_and_keeps_the_board(self):
        def refused(url, **kw):
            raise ConnectionError("connection refused")
        payload = {"jobs": [self._posting(30, None), self._posting(31, None),
                            self._posting(32, None), self._posting(33, None),
                            self._posting(34, "Toronto, ON")]}
        jobs, fake = self.run_adapter(
            greenhouse, greenhouse.fetch_greenhouse, self.BOARD,
            [("GET", f"{self.LIST}/30",
              jresp(status=500, payload={"offices": [{"name": "Not trusted"}]})),
             ("GET", f"{self.LIST}/31", refused),
             ("GET", f"{self.LIST}/32", jresp(text="<html>not json</html>")),
             ("GET", f"{self.LIST}/33", jresp(payload=[{"name": "Remote"}])),
             ("GET", self.LIST, jresp(payload=payload))])
        self.assert_contract(jobs)
        self.assertEqual([j["id"] for j in jobs],
                         ["gh:later:30", "gh:later:31", "gh:later:32", "gh:later:33",
                          "gh:later:34"])
        self.assertEqual([j["location"] for j in jobs], ["", "", "", "", "Toronto, ON"])
        self.assertEqual(len(self._detail_calls(fake)), 4)


class TestGreenhouseDescribe(AdapterTestCase):
    """The inbox's description hook reads the per-job API, whose `content` is the
    description's HTML escaped once more (Cresta, 2026-12-20). The job page won't do:
    a sampled custom-domain page had no JobPosting data."""

    # "&amp;amp;" is a literal "&" in the description: escaped as HTML, then again.
    DETAIL = {"id": 123, "title": "Data Intern",
              "content": "&lt;p&gt;Build things &amp;amp; ship.&lt;/p&gt;"
                         "&lt;ul&gt;&lt;li&gt;Python&lt;/li&gt;&lt;/ul&gt;"}

    def job(self, board, job_id=123):
        """A job as fetch_greenhouse builds it for `board`."""
        listed = {"id": job_id, "title": "Data Intern", "location": {"name": "Remote"},
                  "absolute_url": "https://job-boards.greenhouse.io/acme/jobs/123"}
        [job], _ = self.run_adapter(greenhouse, greenhouse.fetch_greenhouse, board, [
            ("GET", "boards-api.greenhouse.io/v1/boards/acme/jobs",
             jresp(payload={"jobs": [listed]}))])
        return job

    def describe(self, job, board, rules):
        with fakehttp.offline(greenhouse, rules) as fake:
            return greenhouse.describe(job, board), fake

    def test_description_from_the_per_job_api(self):
        board = {"url": "https://job-boards.greenhouse.io/acme"}
        text, fake = self.describe(self.job(board), board, [
            ("GET", "boards-api.greenhouse.io", jresp(payload=self.DETAIL))])
        self.assertEqual(text, "Build things & ship.\n\n- Python")
        self.assertEqual([c[1] for c in fake.calls],
                         ["https://boards-api.greenhouse.io/v1/boards/acme/jobs/123"])

    def test_white_labelled_board_uses_its_pinned_token(self):
        board = {"url": "https://www.acme.com/careers", "token": "acme"}
        text, fake = self.describe(self.job(board), board, [
            ("GET", "boards-api.greenhouse.io", jresp(payload=self.DETAIL))])
        self.assertEqual(text, "Build things & ship.\n\n- Python")
        self.assertEqual([c[1] for c in fake.calls],
                         ["https://boards-api.greenhouse.io/v1/boards/acme/jobs/123"])

    def test_no_content_is_blank(self):
        board = {"url": "https://job-boards.greenhouse.io/acme"}
        text, _ = self.describe(self.job(board), board, [
            ("GET", "boards-api.greenhouse.io", jresp(payload={"id": 123, "content": None}))])
        self.assertEqual(text, "")

    def test_failing_response_raises(self):
        """The inbox step treats a raised error as "not fetched"."""
        board = {"url": "https://job-boards.greenhouse.io/acme"}
        with self.assertRaises(RuntimeError):  # FakeResponse.raise_for_status
            self.describe(self.job(board), board,
                          [("GET", "boards-api.greenhouse.io", jresp(status=404))])

    def test_posting_with_no_id_is_blank_without_a_request(self):
        """make_job keys an id-less posting on its title and location: there is no
        per-job endpoint to ask."""
        board = {"url": "https://job-boards.greenhouse.io/acme"}
        job = self.job(board, job_id=None)
        self.assertEqual(job["id"], "gh:acme:Data Intern|Remote")
        text, fake = self.describe(job, board, [])
        self.assertEqual((text, fake.calls), ("", []))


class TestLever(AdapterTestCase):
    def test_normalizes_and_converts_epoch(self):
        payload = [{
            "id": "abc-1", "text": "Data Intern",
            "categories": {"location": "Remote"},
            "createdAt": 1704067200000,  # 2024-01-01 UTC
            "hostedUrl": "https://jobs.lever.co/acme/abc-1",
        }]
        jobs, _ = self.run_adapter(
            lever, lever.fetch_lever,
            {"url": "https://jobs.lever.co/acme"},
            [("GET", "api.lever.co/v0/postings/acme", jresp(payload=payload))])
        self.assert_contract(jobs)
        j = jobs[0]
        self.assertEqual(j["id"], "lever:acme:abc-1")
        self.assertEqual(j["location"], "Remote")
        self.assertEqual(j["posted"], "2024-01-01")
        self.assertEqual(j["company"], "acme")  # falls back to slug

    def test_all_locations(self):
        payload = [{
            "id": "ml-1", "text": "ML Engineer",
            "categories": {
                "location": "Toronto, ON",
                "allLocations": ["Toronto, ON", "Pittsburgh, PA",
                                 "San Francisco, CA"],
            },
            "createdAt": 1720000000000,
            "hostedUrl": "https://jobs.lever.co/acme/ml-1",
        }]
        jobs, _ = self.run_adapter(
            lever, lever.fetch_lever,
            {"url": "https://jobs.lever.co/acme"},
            [("GET", "api.lever.co/v0/postings/acme",
              jresp(payload=payload))])
        self.assert_contract(jobs)
        self.assertEqual(
            jobs[0]["location"],
            "Toronto, ON ; Pittsburgh, PA ; San Francisco, CA")


class TestLeverDescribe(AdapterTestCase):
    """The inbox's description hook reads the per-posting API, which sends the posting
    in parts: `description`, then `lists` (a heading and its <li> items each), then
    `additional`. The job page's JobPosting joins them with a literal "\\n" (Achievers,
    2026-12-20)."""

    POSTING = {
        "id": "abc-1", "text": "Data Intern",
        "description": "<div>Build things &amp; ship.</div>",
        "lists": [{"text": "What you'll do in R&D", "content": "<li>Python</li><li>SQL</li>"},
                  {"text": "Nice to have", "content": "<li>Go</li>"}],
        "additional": "<div>We hire everywhere.</div>"}

    def job(self, board):
        """A job as fetch_lever builds it for `board`."""
        listed = {"id": "abc-1", "text": "Data Intern", "categories": {"location": "Remote"},
                  "hostedUrl": "https://jobs.lever.co/acme/abc-1"}
        [job], _ = self.run_adapter(lever, lever.fetch_lever, board, [
            ("GET", "api.lever.co/v0/postings/acme", jresp(payload=[listed]))])
        return job

    def describe(self, job, board, rules):
        with fakehttp.offline(lever, rules) as fake:
            return lever.describe(job, board), fake

    def test_description_lists_and_closing_from_the_posting_api(self):
        board = {"url": "https://jobs.lever.co/acme"}
        text, fake = self.describe(self.job(board), board, [
            ("GET", "https://api.lever.co/v0/postings/acme/abc-1?mode=json",
             jresp(payload=self.POSTING))])
        self.assertEqual(text, "Build things & ship.\n\nWhat you'll do in R&D\n\n- Python\n- SQL"
                               "\n\nNice to have\n\n- Go\n\nWe hire everywhere.")
        self.assertEqual(len(fake.calls), 1)

    def test_white_labelled_board_uses_its_pinned_slug(self):
        board = {"url": "https://www.acme.com/careers", "company": "acme"}
        text, _ = self.describe(self.job(board), board, [
            ("GET", "api.lever.co/v0/postings/acme/abc-1", jresp(payload=self.POSTING))])
        self.assertTrue(text.startswith("Build things & ship."))

    def test_missing_parts_are_skipped(self):
        board = {"url": "https://jobs.lever.co/acme"}
        posting = {"id": "abc-1", "description": "<p>Only this.</p>", "lists": None,
                   "additional": None}
        text, _ = self.describe(self.job(board), board,
                                [("GET", "/postings/acme/abc-1", jresp(payload=posting))])
        self.assertEqual(text, "Only this.")

    def test_failing_response_raises(self):
        """The inbox step treats a raised error as "not fetched"."""
        board = {"url": "https://jobs.lever.co/acme"}
        with self.assertRaises(RuntimeError):  # FakeResponse.raise_for_status
            self.describe(self.job(board), board,
                          [("GET", "/postings/acme/abc-1", jresp(status=404))])


class TestAshby(AdapterTestCase):
    def test_normalizes(self):
        payload = {"jobs": [{
            "id": "xyz", "title": "New Grad Engineer", "location": "Vancouver, BC",
            "publishedDate": "2026-02-01T00:00:00Z",
            "jobUrl": "https://jobs.ashbyhq.com/acme/xyz",
        }]}
        jobs, _ = self.run_adapter(
            ashby, ashby.fetch_ashby,
            {"url": "https://jobs.ashbyhq.com/acme"},
            [("GET", "api.ashbyhq.com/posting-api/job-board/acme", jresp(payload=payload))])
        self.assert_contract(jobs)
        self.assertEqual(jobs[0]["id"], "ashby:acme:xyz")
        self.assertEqual(jobs[0]["posted"], "2026-02-01")

    def test_secondary_locations(self):
        payload = {"jobs": [{
            "id": "abc", "title": "Intern - SWE", "location": "San Francisco",
            "secondaryLocations": [
                {"location": "Toronto"},
                {"location": "Remote (US)"},
            ],
            "publishedDate": "2026-06-01T00:00:00Z",
            "jobUrl": "https://jobs.ashbyhq.com/acme/abc",
        }]}
        jobs, _ = self.run_adapter(
            ashby, ashby.fetch_ashby,
            {"url": "https://jobs.ashbyhq.com/acme"},
            [("GET", "api.ashbyhq.com/posting-api/job-board/acme", jresp(payload=payload))])
        self.assert_contract(jobs)
        self.assertEqual(jobs[0]["location"], "San Francisco ; Toronto ; Remote (US)")


class TestAshbyDescribe(JobPageDescribeCase, unittest.TestCase):
    """The job page carries a JobPosting with its paragraphs and lists (Cohere,
    Snowflake, 2026-12-20). The board API sends descriptions too, but only in the
    whole board's list."""

    MODULE = ashby
    BOARD = {"type": "ashby", "url": "https://jobs.ashbyhq.com/cohere"}
    JOB_URL = "https://jobs.ashbyhq.com/cohere/3136a5a5-06fd-4c82-8b72-a43467e6b128"


class TestBambooHR(AdapterTestCase):
    def test_location_and_remote_fallback(self):
        payload = {"result": [
            {"id": 1, "jobOpeningName": "Intern", "location": {"city": "Ottawa", "state": "ON"}},
            {"id": 2, "jobOpeningName": "Remote Intern", "location": {}, "isRemote": True},
        ]}
        jobs, _ = self.run_adapter(
            bamboohr, bamboohr.fetch_bamboohr,
            {"url": "https://acme.bamboohr.com/careers"},
            [("GET", "acme.bamboohr.com/careers/list", jresp(payload=payload))])
        self.assert_contract(jobs)
        self.assertEqual(jobs[0]["id"], "bamboo:acme:1")
        self.assertEqual(jobs[0]["location"], "Ottawa, ON")
        self.assertEqual(jobs[1]["location"], "Remote")  # empty location, isRemote

    def test_remote_posting_reads_ats_location(self):
        # Plurilock / Intercept (2026-12): remote postings (locationType "1")
        # leave the office `location` null and put the region in `atsLocation`.
        payload = {"result": [
            {"id": "48", "jobOpeningName": "Product Co-op",
             "location": {"city": None, "state": None},
             "atsLocation": {"country": "Canada", "state": "Ontario",
                             "province": None, "city": "Toronto"},
             "isRemote": None, "locationType": "1"},
        ]}
        jobs, _ = self.run_adapter(
            bamboohr, bamboohr.fetch_bamboohr,
            {"url": "https://acme.bamboohr.com/careers"},
            [("GET", "acme.bamboohr.com/careers/list", jresp(payload=payload))])
        self.assert_contract(jobs)
        self.assertEqual(jobs[0]["location"], "Toronto, Ontario, Canada (Remote)")

    def test_ats_location_province_variant(self):
        # Plurilock 107: the region is in `province`, `state` is null.
        payload = {"result": [
            {"id": "107", "jobOpeningName": "General Accountant",
             "location": {"city": None, "state": None},
             "atsLocation": {"country": "Philippines", "state": None,
                             "province": "Manila", "city": "Tondo"},
             "isRemote": None, "locationType": "1"},
        ]}
        jobs, _ = self.run_adapter(
            bamboohr, bamboohr.fetch_bamboohr,
            {"url": "https://acme.bamboohr.com/careers"},
            [("GET", "acme.bamboohr.com/careers/list", jresp(payload=payload))])
        self.assert_contract(jobs)
        self.assertEqual(jobs[0]["location"], "Tondo, Manila, Philippines (Remote)")

    def test_office_location_wins_over_ats_location(self):
        # Birdseye 182 fills both; atsLocation is only a fallback.
        payload = {"result": [
            {"id": "182", "jobOpeningName": "Security Monitoring Agent",
             "location": {"city": "Belgrade", "state": "New Belgrade"},
             "atsLocation": {"country": "Serbia", "state": None,
                             "province": "New Belgrade", "city": "Belgrade"},
             "isRemote": None, "locationType": "0"},
        ]}
        jobs, _ = self.run_adapter(
            bamboohr, bamboohr.fetch_bamboohr,
            {"url": "https://acme.bamboohr.com/careers"},
            [("GET", "acme.bamboohr.com/careers/list", jresp(payload=payload))])
        self.assert_contract(jobs)
        self.assertEqual(jobs[0]["location"], "Belgrade, New Belgrade")

    def test_ats_location_remote_suffix_follows_remote_flags(self):
        # The suffix comes from locationType "1" or isRemote, not from atsLocation.
        ats = {"country": "Canada", "state": "Ontario", "province": None, "city": "Ottawa"}
        payload = {"result": [
            {"id": "1", "jobOpeningName": "A", "location": {}, "atsLocation": ats,
             "isRemote": None, "locationType": "0"},
            {"id": "2", "jobOpeningName": "B", "location": {}, "atsLocation": ats,
             "isRemote": True, "locationType": "0"},
        ]}
        jobs, _ = self.run_adapter(
            bamboohr, bamboohr.fetch_bamboohr,
            {"url": "https://acme.bamboohr.com/careers"},
            [("GET", "acme.bamboohr.com/careers/list", jresp(payload=payload))])
        self.assert_contract(jobs)
        self.assertEqual(jobs[0]["location"], "Ottawa, Ontario, Canada")
        self.assertEqual(jobs[1]["location"], "Ottawa, Ontario, Canada (Remote)")


class TestBambooHRDescribe(ApiDescribeCase):
    """The description comes from the careers detail JSON (Plurilock, 2026-12-20)."""

    BOARD = {"url": "https://acme.bamboohr.com/careers"}
    DETAIL = {"meta": {}, "result": {"jobOpening": {
        "jobOpeningName": "Data Intern",
        "description": "<p>Build things &amp; ship.</p><ul><li>Python</li></ul>"}}}

    def job(self, job_id="104"):
        listed = {"id": job_id, "jobOpeningName": "Data Intern",
                  "location": {"city": "Ottawa", "state": "ON"}}
        [job], _ = self.run_adapter(bamboohr, bamboohr.fetch_bamboohr, self.BOARD, [
            ("GET", "acme.bamboohr.com/careers/list", jresp(payload={"result": [listed]}))])
        return job

    def test_description_from_the_detail_json(self):
        text, fake = self.describe(bamboohr, self.job(), self.BOARD, [
            ("GET", "acme.bamboohr.com/careers/104/detail", jresp(payload=self.DETAIL))])
        self.assertEqual(text, "Build things & ship.\n\n- Python")
        self.assertEqual([c[1] for c in fake.calls],
                         ["https://acme.bamboohr.com/careers/104/detail"])

    def test_failing_response_raises(self):
        """A posting that is gone answers 404; the inbox step treats a raised error as
        "not fetched"."""
        with self.assertRaises(RuntimeError):  # FakeResponse.raise_for_status
            self.describe(bamboohr, self.job(), self.BOARD,
                          [("GET", "acme.bamboohr.com", jresp(status=404))])

    def test_posting_with_no_id_is_blank_without_a_request(self):
        job = self.job(job_id=None)
        self.assertEqual(job["id"], "bamboo:acme:Data Intern|Ottawa, ON")
        text, fake = self.describe(bamboohr, job, self.BOARD, [])
        self.assertEqual((text, fake.calls), ("", []))


class TestRippling(AdapterTestCase):
    def test_normalizes(self):
        payload = [{"uuid": "u1", "name": "Intern",
                    "workLocation": {"label": "Toronto"},
                    "url": "https://ats.rippling.com/acme/jobs/u1"}]
        jobs, _ = self.run_adapter(
            rippling, rippling.fetch_rippling,
            {"url": "https://ats.rippling.com/acme/jobs"},
            [("GET", "api.rippling.com/platform/api/ats/v1/board/acme/jobs", jresp(payload=payload))])
        self.assert_contract(jobs)
        self.assertEqual(jobs[0]["id"], "rippling:acme:u1")
        self.assertEqual(jobs[0]["location"], "Toronto")


class TestRipplingDescribe(ApiDescribeCase):
    """The description comes from the job by uuid, whose `description` holds two HTML
    parts, `company` and `role` (PacketLabs and PureFacts, 2026-12-20)."""

    BOARD = {"url": "https://ats.rippling.com/acme/jobs"}
    API = "https://api.rippling.com/platform/api/ats/v1/board/acme/jobs/u1"

    def job(self, board=None, uuid="u1", slug="acme"):
        listed = {"uuid": uuid, "name": "Data Intern", "workLocation": {"label": "Toronto"},
                  "url": "https://ats.rippling.com/acme/jobs/u1"}
        [job], _ = self.run_adapter(rippling, rippling.fetch_rippling, board or self.BOARD, [
            ("GET", f"board/{slug}/jobs", jresp(payload=[listed]))])
        return job

    def test_company_then_role(self):
        detail = {"uuid": "u1", "description": {
            "company": "<div><body><p>We build.</p></body></div>",
            "role": "<div><body><p>Ship &amp; learn.</p><ul><li>Python</li></ul></body></div>"},
            "jsonLd": None}
        text, fake = self.describe(rippling, self.job(), self.BOARD,
                                   [("GET", self.API, jresp(payload=detail))])
        self.assertEqual(text, "We build.\n\nShip & learn.\n\n- Python")
        self.assertEqual([c[1] for c in fake.calls], [self.API])

    def test_pinned_board_slug(self):
        board = {"url": "https://careers.acme.com/jobs", "board": "acme"}
        detail = {"description": {"role": "<p>Ship.</p>"}}
        text, fake = self.describe(rippling, self.job(board), board,
                                   [("GET", self.API, jresp(payload=detail))])
        self.assertEqual((text, [c[1] for c in fake.calls]), ("Ship.", [self.API]))

    def test_failing_response_raises(self):
        """A posting that is gone answers 404."""
        with self.assertRaises(RuntimeError):  # FakeResponse.raise_for_status
            self.describe(rippling, self.job(), self.BOARD,
                          [("GET", self.API, jresp(status=404))])

    def test_posting_with_no_uuid_is_blank_without_a_request(self):
        job = self.job(uuid=None)
        self.assertEqual(job["id"], "rippling:acme:Data Intern|Toronto")
        text, fake = self.describe(rippling, job, self.BOARD, [])
        self.assertEqual((text, fake.calls), ("", []))


class TestRippleMatch(AdapterTestCase):
    def _job(self, jid, company, role="Engineer"):
        return {"id": jid, "companyName": company, "roleName": role,
                "locations": ["Santa Clara, CA, USA"], "locationType": "Hybrid",
                "postedDate": "2026-06-04T14:13:03.357272",
                "applyUrl": f"https://app.ripplematch.com/v2/public/job/{jid}"}

    def test_pages_filters_by_company_and_stops(self):
        def route(url, **kw):
            page = kw["params"]["page"]
            if page == 1:
                # A leaked other-company row (server filter is a name *search*)
                # must be dropped; has_next drives the second page.
                jobs = [self._job("a1", "Palo Alto Networks"),
                        self._job("x9", "Palo Alto Software")]
                return jresp(payload={"jobs": jobs, "pagination": {
                    "page": 1, "per_page": 20, "total_items": 3, "has_next": True}})
            jobs = [self._job("a2", "Palo Alto Networks")]
            return jresp(payload={"jobs": jobs, "pagination": {
                "page": 2, "per_page": 20, "total_items": 3, "has_next": False}})

        jobs, fake = self.run_adapter(
            ripplematch, ripplematch.fetch_ripplematch,
            {"name": "Palo Alto", "company": "Palo Alto Networks",
             "url": "https://app.ripplematch.com/v2/public/company/palo-alto-networks"},
            [("GET", "app.ripplematch.com/api/public/jobs/unified", route)])
        self.assert_contract(jobs)
        self.assertEqual([j["id"] for j in jobs],
                         ["ripplematch:a1", "ripplematch:a2"])  # x9 filtered out
        self.assertEqual(jobs[0]["url"],
                         "https://app.ripplematch.com/v2/public/job/a1")
        self.assertEqual(jobs[0]["posted"], "2026-06-04")
        self.assertEqual(len([c for c in fake.calls if c[0] == "GET"]), 2)

    def test_no_company_raises(self):
        with self.assertRaises(ValueError):
            ripplematch.fetch_ripplematch({"url": "https://app.ripplematch.com/x"})

    def test_refuses_unnarrowed_universe(self):
        # The live API (2026-12-19) sends no total_items: a company filter it ignores
        # shows as a full first page of other companies with more pages to come. The
        # adapter must bail on page 1, naming the filter, not page through the cap.
        others = [self._job(f"o{n}", f"Company {n}") for n in range(20)]
        big = jresp(payload={"jobs": others, "pagination": {
            "page": 1, "per_page": 20, "has_next": True, "has_prev": False}})
        rules = [("GET", "app.ripplematch.com/api/public/jobs/unified", big)]
        with fakehttp.offline(ripplematch, rules) as fake, \
                self.assertRaisesRegex(ValueError, "'Acme'.*isn't narrowing"):
            ripplematch.fetch_ripplematch(
                {"company": "Acme", "url": "https://app.ripplematch.com/x"})
        self.assertEqual(len(fake.calls), 1)

    def test_empty_first_page_with_more_to_come_is_not_refused(self):
        page = jresp(payload={"jobs": [], "pagination": {"page": 1, "has_next": True}})
        empty = jresp(payload={"jobs": [], "pagination": {"page": 2, "has_next": False}})
        jobs, _ = self.run_adapter(
            ripplematch, ripplematch.fetch_ripplematch,
            {"company": "Acme", "url": "https://app.ripplematch.com/x"},
            [("GET", "app.ripplematch.com/api/public/jobs/unified",
              lambda url, params, **kw: page if params["page"] == 1 else empty)])
        self.assertEqual(jobs, [])


class TestRippleMatchDescribe(ApiDescribeCase):
    """The description comes from the job by id, asked for with the row's source: "rm"
    for a posting on RippleMatch's own job page, "external" for one that links off-site
    (a wrong source answers 503). eBay and an off-site NVIDIA row, 2026-12-21."""

    BOARD = {"name": "Acme", "company": "Acme",
             "url": "https://app.ripplematch.com/v2/public/company/acme"}
    API = "app.ripplematch.com/api/public/jobs/"

    def job(self, apply_url="https://app.ripplematch.com/v2/public/job/a1b2?from=AllJobsPage",
            jid="a1b2"):
        listed = {"id": jid, "companyName": "Acme", "roleName": "Data Intern",
                  "locations": ["Toronto"], "applyUrl": apply_url}
        page = jresp(payload={"jobs": [listed], "pagination": {"has_next": False}})
        [job], _ = self.run_adapter(ripplematch, ripplematch.fetch_ripplematch,
                                    dict(self.BOARD, report_read=lambda **kw: None),
                                    [("GET", "jobs/unified", page)])
        return job

    @staticmethod
    def detail(html):
        return jresp(payload={"job": {}, "descriptionHtml": html, "perks": None})

    def test_own_job_page_asks_for_source_rm(self):
        text, fake = self.describe(ripplematch, self.job(), self.BOARD, [
            ("GET", self.API, self.detail("<p>Ship &amp; learn.</p><ul><li>Python</li></ul>"))])
        self.assertEqual(text, "Ship & learn.\n\n- Python")
        [(_, url, kw)] = fake.calls
        self.assertEqual(url, "https://app.ripplematch.com/api/public/jobs/a1b2")
        self.assertEqual(kw["params"], {"source": "rm"})

    def test_off_site_link_asks_for_source_external(self):
        job = self.job("https://job-api.jobget.com/v1/job/1674?context=x", "05b2-e332")
        text, fake = self.describe(ripplematch, job, self.BOARD,
                                   [("GET", self.API, self.detail("<p>Ship.</p>"))])
        self.assertEqual(text, "Ship.")
        [(_, url, kw)] = fake.calls
        self.assertEqual(url, "https://app.ripplematch.com/api/public/jobs/05b2-e332")
        self.assertEqual(kw["params"], {"source": "external"})

    def test_no_description_is_blank(self):
        text, _ = self.describe(ripplematch, self.job(), self.BOARD,
                                [("GET", self.API, self.detail(None))])
        self.assertEqual(text, "")

    def test_failing_response_raises(self):
        with self.assertRaises(RuntimeError):  # FakeResponse.raise_for_status
            self.describe(ripplematch, self.job(), self.BOARD,
                          [("GET", self.API, jresp(status=503))])

    def test_job_with_the_board_url_is_blank_without_a_request(self):
        """A row with no applyUrl gets the board's URL, which doesn't say its source."""
        text, fake = self.describe(ripplematch, self.job(apply_url=None), self.BOARD, [])
        self.assertEqual((text, fake.calls), ("", []))

    def test_posting_with_no_id_is_blank_without_a_request(self):
        job = self.job(jid=None)
        self.assertEqual(job["id"], "ripplematch:Data Intern|Toronto")
        text, fake = self.describe(ripplematch, job, self.BOARD, [])
        self.assertEqual((text, fake.calls), ("", []))


class TestSmartRecruiters(AdapterTestCase):
    def test_pages_and_stops_on_total(self):
        def route(url, **kw):
            offset = kw["params"]["offset"]
            if offset == 0:
                content = [{"id": f"p{i}", "name": f"Job {i}",
                            "location": {"city": "Toronto", "region": "ON", "country": "CA"},
                            "releasedDate": "2026-01-15T00:00:00Z"} for i in range(100)]
                return jresp(payload={"totalFound": 150, "content": content})
            content = [{"id": f"p{i}", "name": f"Job {i}",
                        "location": {"city": "Montreal", "region": "QC", "country": "CA"},
                        "releasedDate": "2026-01-16T00:00:00Z"} for i in range(100, 150)]
            return jresp(payload={"totalFound": 150, "content": content})

        jobs, fake = self.run_adapter(
            smartrecruiters, smartrecruiters.fetch_smartrecruiters,
            {"url": "https://careers.smartrecruiters.com/Acme"},
            [("GET", "api.smartrecruiters.com/v1/companies/Acme/postings", route)])
        self.assert_contract(jobs)
        self.assertEqual(len(jobs), 150)  # paged twice, then stopped
        self.assertEqual(jobs[0]["id"], "smartrecruiters:Acme:p0")
        self.assertEqual(jobs[0]["location"], "Toronto, ON, CA")
        posts = [c for c in fake.calls if c[0] == "GET"]
        self.assertEqual(len(posts), 2)  # exactly two pages, no spin

    def test_vanity_company_resolved_from_page(self):
        """On a vanity domain the path segment is not the company id, so it is
        resolved from the page and the API is queried with THAT id."""
        page = ('<html><script>widget({"company_code": "Dexterra",'
                '"job_title": "true"})</script></html>')
        posting = {"id": "j1", "name": "Cleaner",
                   "location": {"city": "Calgary", "region": "AB", "country": "CA"},
                   "releasedDate": "2026-02-01T00:00:00Z"}
        jobs, fake = self.run_adapter(
            smartrecruiters, smartrecruiters.fetch_smartrecruiters,
            {"name": "Dexterra Group", "url": "https://dexterra.com/en-ca/careers/find-a-job/"},
            [("GET", "dexterra.com/en-ca/careers/find-a-job/", jresp(text=page)),
             ("GET", "api.smartrecruiters.com/v1/companies/Dexterra/postings",
              jresp(payload={"totalFound": 1, "content": [posting]}))])
        self.assert_contract(jobs)
        self.assertEqual(jobs[0]["id"], "smartrecruiters:Dexterra:j1")
        # "en-ca" must never be queried — that's the bug this guards.
        self.assertFalse([u for m, u, _ in fake.calls if "companies/en-ca/" in u])

    def test_on_ats_host_needs_no_page_lookup(self):
        """careers.smartrecruiters.com/<company> is authoritative — don't fetch the page."""
        posting = {"id": "j2", "name": "Engineer",
                   "location": {"city": "Ottawa", "region": "ON", "country": "CA"},
                   "releasedDate": "2026-02-01T00:00:00Z"}
        jobs, fake = self.run_adapter(
            smartrecruiters, smartrecruiters.fetch_smartrecruiters,
            {"name": "General Dynamics", "url": "https://careers.smartrecruiters.com/GDMSI/"},
            [("GET", "api.smartrecruiters.com/v1/companies/GDMSI/postings",
              jresp(payload={"totalFound": 1, "content": [posting]}))])
        self.assert_contract(jobs)
        self.assertEqual(jobs[0]["id"], "smartrecruiters:GDMSI:j2")
        self.assertTrue(all("api.smartrecruiters.com" in u for m, u, _ in fake.calls),
                        "on-ATS board must not fetch the careers page")

    def test_stale_pinned_company_self_heals(self):
        """A wrong/stale pinned id returns 200 + zero postings rather than raising,
        so an empty first page re-resolves once from the page and retries."""
        page = '<a href="https://jobs.smartrecruiters.com/EgisGroup/744000141166055">Job</a>'
        posting = {"id": "j3", "name": "Architect",
                   "location": {"city": "Paris", "region": "", "country": "FR"},
                   "releasedDate": "2026-02-02T00:00:00Z"}
        jobs, fake = self.run_adapter(
            smartrecruiters, smartrecruiters.fetch_smartrecruiters,
            {"name": "Egis", "company": "jobs", "url": "https://jobs.egis-group.com/jobs"},
            [("GET", "api.smartrecruiters.com/v1/companies/jobs/postings",
              jresp(payload={"totalFound": 0, "content": []})),
             ("GET", "jobs.egis-group.com/jobs", jresp(text=page)),
             ("GET", "api.smartrecruiters.com/v1/companies/EgisGroup/postings",
              jresp(payload={"totalFound": 1, "content": [posting]}))])
        self.assert_contract(jobs)
        self.assertEqual(jobs[0]["id"], "smartrecruiters:EgisGroup:j3")

    def test_extract_smartrecruiters_company(self):
        ex = smartrecruiters.extract_smartrecruiters_company
        self.assertEqual(ex('x widget({"company_code": "Assent", "n": 1})'), "Assent")
        self.assertEqual(ex('<a href="//jobs.smartrecruiters.com/Dexterra/744000140521671">'),
                         "Dexterra")
        self.assertEqual(ex('smartrecruiters.com/my-applications/EgisGroup?dcr_ci=EgisGroup'),
                         "EgisGroup")
        # An asset path must not be mistaken for a company id.
        self.assertIsNone(
            ex('<script src="https://static.smartrecruiters.com/job-widget/1.6.2/'
               'script/smart_widget.js"></script>'))
        self.assertIsNone(ex("<html>nothing here</html>"))


class TestSmartRecruitersDescribe(ApiDescribeCase):
    """The description comes from the posting by id, whose `jobAd.sections` are titled
    HTML parts (GDMSI, 2026-12-20)."""

    BOARD = {"url": "https://careers.smartrecruiters.com/GDMSI/"}
    API = "https://api.smartrecruiters.com/v1/companies/GDMSI/postings/744000167958729"
    DETAIL = {"id": "744000167958729", "jobAd": {"sections": {
        "companyDescription": {"title": "Company Description", "text": "<p>We build.</p>"},
        "jobDescription": {"title": "Job Description", "text": "<p>Ship &amp; learn.</p>"},
        "qualifications": {"title": "Qualifications", "text": "<ul><li>Python</li></ul>"},
        "additionalInformation": {"title": "Additional Information", "text": None}}}}

    def job(self, board, company="GDMSI", rules=(), posting_id="744000167958729"):
        posting = {"id": posting_id, "name": "Data Intern", "location": {"city": "Ottawa"}}
        [job], _ = self.run_adapter(
            smartrecruiters, smartrecruiters.fetch_smartrecruiters, board,
            [*rules, ("GET", f"api.smartrecruiters.com/v1/companies/{company}/postings",
                      jresp(payload={"totalFound": 1, "content": [posting]}))])
        return job

    def test_titled_sections_in_order(self):
        text, fake = self.describe(smartrecruiters, self.job(self.BOARD), self.BOARD,
                                   [("GET", self.API, jresp(payload=self.DETAIL))])
        self.assertEqual(text, "Company Description\n\nWe build.\n\nJob Description\n\n"
                               "Ship & learn.\n\nQualifications\n\n- Python")
        self.assertEqual([c[1] for c in fake.calls], [self.API])

    def test_vanity_board_uses_the_company_id_the_fetch_resolved(self):
        """The id carries the company the fetch read from the vanity page, so describe
        fetches no page of its own."""
        board = {"url": "https://jobs.egis-group.com/jobs"}
        page = '<a href="https://jobs.smartrecruiters.com/EgisGroup/744000141166055">Job</a>'
        job = self.job(board, company="EgisGroup", posting_id="744000141166055",
                       rules=[("GET", "jobs.egis-group.com/jobs", jresp(text=page))])
        api = "https://api.smartrecruiters.com/v1/companies/EgisGroup/postings/744000141166055"
        text, fake = self.describe(smartrecruiters, job, board,
                                   [("GET", api, jresp(payload=self.DETAIL))])
        self.assertTrue(text.startswith("Company Description"))
        self.assertEqual([c[1] for c in fake.calls], [api])

    def test_failing_response_raises(self):
        """A posting that is gone answers 404."""
        with self.assertRaises(RuntimeError):  # FakeResponse.raise_for_status
            self.describe(smartrecruiters, self.job(self.BOARD), self.BOARD,
                          [("GET", self.API, jresp(status=404))])

    def test_posting_with_no_id_is_blank_without_a_request(self):
        job = self.job(self.BOARD, posting_id=None)
        self.assertEqual(job["id"], "smartrecruiters:GDMSI:Data Intern|Ottawa")
        text, fake = self.describe(smartrecruiters, job, self.BOARD, [])
        self.assertEqual((text, fake.calls), ("", []))


class TestOracle(AdapterTestCase):
    def test_pages_and_stops_on_total(self):
        def route(url, **kw):
            offset = int(kw["params"]["finder"].split("offset=")[1])
            if offset == 0:
                reqs = [{"Id": i, "Title": f"Job {i}", "PrimaryLocation": "Calgary, AB",
                         "PostedDate": "2026-01-15"} for i in range(200)]
                return jresp(payload={"items": [{"TotalJobsCount": 250, "requisitionList": reqs}]})
            reqs = [{"Id": i, "Title": f"Job {i}", "PrimaryLocation": "Edmonton, AB",
                     "PostedDate": "2026-01-16"} for i in range(200, 250)]
            return jresp(payload={"items": [{"TotalJobsCount": 250, "requisitionList": reqs}]})

        jobs, fake = self.run_adapter(
            oracle, oracle.fetch_oracle,
            {"url": "https://acme.fa.ca2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1/jobs"},
            [("GET", "acme.fa.ca2.oraclecloud.com/hcmRestApi", route)])
        self.assert_contract(jobs)
        self.assertEqual(len(jobs), 250)
        self.assertEqual(jobs[0]["id"], "oracle:acme.fa.ca2.oraclecloud.com:0")
        self.assertEqual(len([c for c in fake.calls if c[0] == "GET"]), 2)

    def test_fans_out_remaining_pages_in_offset_order(self):
        """Past page 0 the offsets are all computable from TotalJobsCount, so they are
        fetched in parallel — the list must still read in offset order, and every
        page must be requested exactly once."""
        def route(url, **kw):
            offset = int(kw["params"]["finder"].split("offset=")[1])
            reqs = [{"Id": i, "Title": f"Job {i}"} for i in range(offset, min(offset + 200, 850))]
            return jresp(payload={"items": [{"TotalJobsCount": 850, "requisitionList": reqs}]})

        jobs, fake = self.run_adapter(
            oracle, oracle.fetch_oracle,
            {"url": "https://acme.fa.ca2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1/jobs"},
            [("GET", "acme.fa.ca2.oraclecloud.com/hcmRestApi", route)])
        self.assert_contract(jobs)
        self.assertEqual([j["id"] for j in jobs],
                         [f"oracle:acme.fa.ca2.oraclecloud.com:{i}" for i in range(850)])
        self.assertEqual(sorted(int(c[2]["params"]["finder"].split("offset=")[1])
                                for c in fake.calls), [0, 200, 400, 600, 800])

    def test_vanity_host_resolved_from_page(self):
        """A vanity domain can't serve the API; the real *.oraclecloud.com host is
        resolved up front from the page HTML, and the API is hit on THAT host."""
        page = ('<html>...var apiHost="eeho.fa.us2.oraclecloud.com";'
                '<a href="//eeho.fa.us2.oraclecloud.com/hcmUI">...</html>')
        reqs = [{"Id": 7, "Title": "Intern", "PrimaryLocation": "Austin, TX",
                 "PostedDate": "2026-02-01"}]
        jobs, fake = self.run_adapter(
            oracle, oracle.fetch_oracle,
            {"name": "Oracle", "url": "https://careers.oracle.com/en/sites/jobsearch/jobs"},
            [("GET", "careers.oracle.com/hcmRestApi", jresp(text="<html>404</html>")),
             ("GET", "eeho.fa.us2.oraclecloud.com/hcmRestApi",
              jresp(payload={"items": [{"TotalJobsCount": 1, "requisitionList": reqs}]})),
             ("GET", "careers.oracle.com/en/sites/jobsearch/jobs", jresp(text=page))])
        self.assert_contract(jobs)
        self.assertEqual(jobs[0]["id"], "oracle:eeho.fa.us2.oraclecloud.com:7")
        # Proactive resolve means the vanity /hcmRestApi is never even called.
        api_hosts = [u for m, u, _ in fake.calls if "/hcmRestApi" in u]
        self.assertTrue(api_hosts and all("oraclecloud.com" in u for u in api_hosts),
                        "API must be hit on the resolved oraclecloud host")

    def test_stale_pinned_pod_self_heals(self):
        """A pinned pod that stops serving JSON (re-pointed tenant) is re-resolved
        once from the vanity page, then the retry succeeds on the fresh host."""
        page = '<a href="//new.fa.us2.oraclecloud.com/hcmUI">go</a>'
        reqs = [{"Id": 3, "Title": "Intern", "PrimaryLocation": "Reston, VA",
                 "PostedDate": "2026-02-02"}]
        jobs, fake = self.run_adapter(
            oracle, oracle.fetch_oracle,
            {"name": "Akamai", "host": "old.fa.us2.oraclecloud.com",
             "url": "https://jobs.akamai.com/en/sites/CX_1"},
            [("GET", "old.fa.us2.oraclecloud.com/hcmRestApi", jresp(text="<html>gone</html>")),
             ("GET", "new.fa.us2.oraclecloud.com/hcmRestApi",
              jresp(payload={"items": [{"TotalJobsCount": 1, "requisitionList": reqs}]})),
             ("GET", "jobs.akamai.com/en/sites/CX_1", jresp(text=page))])
        self.assert_contract(jobs)
        self.assertEqual(jobs[0]["id"], "oracle:new.fa.us2.oraclecloud.com:3")

    # What JP Morgan Chase's API and career page both sent on 2026-12-24, as a 302 with
    # no redirect to follow.
    OUTAGE = jresp(status=302, headers={"Content-Type": "text/html"},
                   text="<!DOCTYPE html><html><head><title>\n  Unplanned Outage\n</title></head>"
                        "<body><p>We'll be back soon.</p></body></html>")
    OUTAGE_ERROR = 'site sent a web page, not job data (HTTP 302, "Unplanned Outage")'

    def _fetch_board(self, rules, board=None):
        return faults.fetch_offline({"name": "Acme", "type": "oracle",
                 "url": "https://acme.fa.ca2.oraclecloud.com/hcmUI/CandidateExperience/en/"
                        "sites/CX_1/jobs", **(board or {})}, rules)

    def test_outage_page_is_named_in_the_boards_error(self):
        """A site that is down fails its board with what it sent, not a JSON parsing
        error (#191), whichever host the board's API is on."""
        vanity = {"url": "https://careers.acme.com/en/sites/CX_1/jobs"}
        for label, board in (("oraclecloud host", {}), ("vanity host", vanity),
                             ("pinned host", {**vanity, "host": "acme.fa.ca2.oraclecloud.com"})):
            with self.subTest(label):
                result = self._fetch_board([("GET", "", self.OUTAGE)], board)
                self.assertEqual((result.jobs, result.error), ([], self.OUTAGE_ERROR))

    def test_outage_page_on_a_later_page_is_named_in_the_boards_error(self):
        reqs = [{"Id": i, "Title": f"Job {i}"} for i in range(200)]

        def route(url, **kw):
            if kw["params"]["finder"].endswith("offset=0"):
                return jresp(payload={"items": [{"TotalJobsCount": 250,
                                                 "requisitionList": reqs}]})
            return self.OUTAGE

        result = self._fetch_board([("GET", "/hcmRestApi", route)])
        self.assertEqual((result.jobs, result.error), ([], self.OUTAGE_ERROR))

    def test_outage_page_with_an_error_status_is_named_in_the_boards_error(self):
        page = jresp(status=503, text="<html><title>Down for Maintenance</title></html>")
        named = 'site sent a web page, not job data (HTTP 503, "Down for Maintenance")'
        for label, first in (("page 0", page), ("later page", None)):
            def route(url, **kw):
                if kw["params"]["finder"].endswith("offset=0"):
                    return first or jresp(payload={"items": [{
                        "TotalJobsCount": 250,
                        "requisitionList": [{"Id": i, "Title": "Job"} for i in range(200)]}]})
                return page

            with self.subTest(label):
                result = self._fetch_board([("GET", "/hcmRestApi", route)])
                self.assertEqual((result.jobs, result.error), ([], named))

    def test_outage_page_on_the_re_resolved_host_is_named_in_the_boards_error(self):
        result = self._fetch_board(
            [("GET", "acme.fa.ca2.oraclecloud.com/hcmRestApi", jresp(text="<html>gone</html>")),
             ("GET", "new.fa.us2.oraclecloud.com/hcmRestApi", self.OUTAGE),
             ("GET", "/sites/CX_1/jobs", jresp(text='<a href="//new.fa.us2.oraclecloud.com">'))])
        self.assertEqual((result.jobs, result.error), ([], self.OUTAGE_ERROR))

    def test_outage_page_is_named_when_the_career_page_cannot_be_reached(self):
        """The career page is only asked for a newer host: failing to reach it doesn't
        replace what the API sent."""
        def unreachable(url, **kw):
            raise OSError("career page is down")

        result = self._fetch_board([("GET", "/hcmRestApi", self.OUTAGE),
                                    ("GET", "/sites/CX_1/jobs", unreachable)])
        self.assertEqual((result.jobs, result.error), ([], self.OUTAGE_ERROR))

    def test_other_non_json_answers_give_the_status(self):
        """No title to quote, an undeclared charset, and an answer that isn't a page."""
        html = {"Content-Type": "text/html"}
        for label, answer, error in (
                ("page with no title", jresp(text="<html>gone</html>"),
                 "site sent a web page, not job data (HTTP 200)"),
                ("title in undeclared UTF-8",
                 jresp(status=302, headers=html, body="<title>Site – R&amp;D</title>".encode()),
                 'site sent a web page, not job data (HTTP 302, "Site – R&D")'),
                ("empty answer", jresp(status=202),
                 "site sent an answer that isn't JSON (HTTP 202)")):
            with self.subTest(label):
                result = self._fetch_board([("GET", "", answer)])
                self.assertEqual((result.jobs, result.error), ([], error))

    def test_extract_oracle_host(self):
        self.assertEqual(
            oracle.extract_oracle_host('x //fa-extu-saasfaprod1.fa.ocs.oraclecloud.com/y'),
            "fa-extu-saasfaprod1.fa.ocs.oraclecloud.com")
        self.assertIsNone(oracle.extract_oracle_host("<html>no host here</html>"))

    def test_secondary_locations(self):
        reqs = [{"Id": 1, "Title": "SDE", "PostedDate": "2026-03-01",
                 "PrimaryLocation": "United States",
                 "secondaryLocations": [
                     {"Name": "Toronto, ON, Canada"},
                     {"Name": "Vancouver, BC, Canada"},
                 ]}]
        jobs, _ = self.run_adapter(
            oracle, oracle.fetch_oracle,
            {"url": "https://a.fa.us2.oraclecloud.com"
                    "/hcmUI/CandidateExperience/en/sites/CX_1/jobs"},
            [("GET", "a.fa.us2.oraclecloud.com/hcmRestApi",
              jresp(payload={"items": [{"TotalJobsCount": 1,
                                        "requisitionList": reqs}]}))])
        self.assert_contract(jobs)
        self.assertEqual(
            jobs[0]["location"],
            "United States ; Toronto, ON, Canada"
            " ; Vancouver, BC, Canada")


class TestOracleDescribe(ApiDescribeCase):
    """The description comes from the requisition-details finder, in five HTML fields
    (Seaspan, Definity, Fortinet and Metrolinx, 2026-12-20): the role's own, then the
    corporate and organization descriptions, which tenants fill with anything from a
    company blurb to a security-clearance requirement."""

    BOARD = {"url": "https://acme.fa.ca2.oraclecloud.com/hcmUI/CandidateExperience/en/"
                    "sites/CX_1/jobs"}
    DETAILS = ("https://acme.fa.ca2.oraclecloud.com/hcmRestApi/resources/latest/"
               "recruitingCEJobRequisitionDetails")
    DETAIL = {"items": [{
        "Id": "9274", "Title": "Data Intern",
        "CorporateDescriptionStr": "<p>We build ships.</p>",
        "ExternalDescriptionStr": "<p>Plan &amp; test.</p>",
        "ExternalResponsibilitiesStr": "<ul><li>Pressure tests</li></ul>",
        "ExternalQualificationsStr": "<ul><li>Python</li></ul>",
        "OrganizationDescriptionStr": "<div>Needs Reliability Status.</div>",
        "InternalResponsibilitiesStr": "<p>Internal only</p>",
        "ShortDescriptionStr": "Summary"}], "count": 1}

    def job(self, board=None, host="acme.fa.ca2.oraclecloud.com", rules=(), req_id="9274"):
        reqs = [{"Id": req_id, "Title": "Data Intern", "PrimaryLocation": "Toronto"}]
        [job], _ = self.run_adapter(oracle, oracle.fetch_oracle, board or self.BOARD, [
            *rules, ("GET", f"{host}/hcmRestApi", jresp(payload={
                "items": [{"TotalJobsCount": 1, "requisitionList": reqs}]}))])
        return job

    def test_the_roles_fields_then_the_corporate_and_organization_ones(self):
        text, fake = self.describe(oracle, self.job(), self.BOARD,
                                   [("GET", self.DETAILS, jresp(payload=self.DETAIL))])
        self.assertEqual(text, "Plan & test.\n\nResponsibilities\n\n- Pressure tests\n\n"
                               "Qualifications\n\n- Python\n\nWe build ships.\n\n"
                               "Needs Reliability Status.")
        [(_, url, kw)] = fake.calls
        self.assertEqual(url, self.DETAILS)
        self.assertEqual(kw["params"], {"onlyData": "true",
                                        "finder": 'ById;Id="9274",siteNumber=CX_1'})

    def test_vanity_board_uses_the_host_the_fetch_resolved(self):
        """The id carries the *.oraclecloud.com host the fetch read from the vanity
        page, so describe fetches no page of its own."""
        board = {"url": "https://careers.acme.com/en/sites/jobsearch/jobs"}
        page = '<a href="//eeho.fa.us2.oraclecloud.com/hcmUI">go</a>'
        job = self.job(board, host="eeho.fa.us2.oraclecloud.com",
                       rules=[("GET", "careers.acme.com/en/sites", jresp(text=page))])
        text, fake = self.describe(oracle, job, board,
                                   [("GET", "eeho.fa.us2.oraclecloud.com/hcmRestApi",
                                     jresp(payload=self.DETAIL))])
        self.assertTrue(text.startswith("Plan & test."))
        [(_, url, kw)] = fake.calls
        self.assertEqual(url, "https://eeho.fa.us2.oraclecloud.com/hcmRestApi/resources/"
                              "latest/recruitingCEJobRequisitionDetails")
        self.assertEqual(kw["params"]["finder"], 'ById;Id="9274",siteNumber=jobsearch')

    def test_unknown_requisition_raises(self):
        """Oracle answers an id it doesn't have with 200 and no items: not fetched,
        rather than a blank description."""
        with self.assertRaises(LookupError):
            self.describe(oracle, self.job(), self.BOARD,
                          [("GET", self.DETAILS, jresp(payload={"items": [], "count": 0}))])

    def test_failing_response_raises(self):
        with self.assertRaises(RuntimeError):  # FakeResponse.raise_for_status
            self.describe(oracle, self.job(), self.BOARD,
                          [("GET", self.DETAILS, jresp(status=500))])

    def test_outage_page_is_named_in_the_error(self):
        with self.assertRaises(ValueError) as raised:
            self.describe(oracle, self.job(), self.BOARD,
                          [("GET", self.DETAILS, TestOracle.OUTAGE)])
        self.assertEqual(str(raised.exception), TestOracle.OUTAGE_ERROR)

    def test_posting_with_no_id_is_blank_without_a_request(self):
        job = self.job(req_id=None)
        self.assertEqual(job["id"], "oracle:acme.fa.ca2.oraclecloud.com:Data Intern|Toronto")
        text, fake = self.describe(oracle, job, self.BOARD, [])
        self.assertEqual((text, fake.calls), ("", []))


class TestUKGDescribe(MarkupDescribeCase, unittest.TestCase):
    """The job page has no JobPosting; it hands the posting to its script as JSON, in
    `new US.Opportunity.CandidateOpportunityDetail({...})`, `Description` holding the
    HTML (MNP, 2026-12-21)."""

    MODULE = ukg
    BOARD = {"type": "ukg", "url": "https://recruiting.ultipro.ca/ACME5000/JobBoard/g-1/"}
    JOB_URL = ("https://recruiting.ultipro.ca/ACME5000/JobBoard/g-1/OpportunityDetail"
               "?opportunityId=9b8e")

    def page(self, posting):
        return ('<span data-automation="job-description" data-bind="html: Description"></span>'
                '<script>\n    $(function () {\n        var opportunity = '
                f'new US.Opportunity.CandidateOpportunityDetail({json.dumps(posting)});\n'
                '        var renderer = new US.Opportunity.OpportunityRenderViewModel({\n'
                '            opportunity: opportunity, Description: "Not this" });</script>')

    def test_description_from_the_embedded_posting(self):
        text, calls = self.describe(self.page({
            "Id": "9b8e", "Title": "Data Intern", "Locations": [{"LocalizedName": None}],
            "Description": "<p>Build things &amp; ship.</p>\n<ul><li>Python</li></ul>",
            "EqualOpportunityEmployerDescription": None}))
        self.assertEqual(text, "Build things & ship.\n\n- Python")
        self.assertEqual(calls, [self.JOB_URL])

    def test_posting_without_a_description_is_blank(self):
        text, _ = self.describe(self.page({"Id": "9b8e", "Description": None}))
        self.assertEqual(text, "")

    def test_posting_after_whitespace(self):
        page = self.page({"Description": "<p>Text.</p>"}).replace("Detail({", "Detail(\n  {")
        text, _ = self.describe(page)
        self.assertEqual(text, "Text.")

    def test_embedded_posting_that_isnt_json_raises(self):
        with self.assertRaises(ValueError):
            self.describe("<script>new US.Opportunity.CandidateOpportunityDetail({Id: 1});"
                          "</script>")

    def test_closed_posting_is_blank(self):
        """An unknown opportunity gets a page with no posting on it (MNP, 2026-12-21)."""
        text, _ = self.describe('<script>var x = 1;</script><h1>Opportunity not found</h1>')
        self.assertEqual(text, "")


class TestUKG(AdapterTestCase):
    def test_pages_and_stops_on_total(self):
        def route(url, **kw):
            skip = kw["json"]["opportunitySearch"]["Skip"]
            if skip == 0:
                opps = [{"Id": i, "Title": f"Job {i}",
                         "Locations": [{"LocalizedDescription": "Toronto, ON"}],
                         "PostedDate": "2026-01-15"} for i in range(100)]
                return jresp(payload={"totalCount": 130, "opportunities": opps})
            opps = [{"Id": i, "Title": f"Job {i}",
                     "Locations": [{"LocalizedDescription": "Ottawa, ON"}],
                     "PostedDate": "2026-01-16"} for i in range(100, 130)]
            return jresp(payload={"totalCount": 130, "opportunities": opps})

        jobs, fake = self.run_adapter(
            ukg, ukg.fetch_ukg,
            {"url": "https://recruiting.ultipro.ca/ACME1000/JobBoard/abc-guid/"},
            [("POST", "recruiting.ultipro.ca/ACME1000/JobBoard/abc-guid/JobBoardView/LoadSearchResults", route)])
        self.assert_contract(jobs)
        self.assertEqual(len(jobs), 130)
        self.assertEqual(jobs[0]["id"], "ukg:ACME1000:0")
        self.assertEqual(jobs[0]["location"], "Toronto, ON")
        self.assertEqual(len([c for c in fake.calls if c[0] == "POST"]), 2)

    def test_null_description_falls_back_to_name_then_address(self):
        # Dream's board sends "LocalizedDescription": null on some locations.
        locations = [
            {"LocalizedDescription": None, "LocalizedName": "Düsseldorf, DEU"},
            {"LocalizedDescription": None, "LocalizedName": None,
             "Address": {"City": "Calgary", "State": {"Code": "AB"},
                         "Country": {"Code": "CAN"}}},
            {"LocalizedDescription": "TOR - 74 Victoria St 8F",
             "LocalizedName": None},
        ]
        payload = {"totalCount": 1, "opportunities": [
            {"Id": 7, "Title": "Analyst", "Locations": locations,
             "PostedDate": "2026-12-01"}]}

        jobs, _ = self.run_adapter(
            ukg, ukg.fetch_ukg,
            {"url": "https://recruiting.ultipro.ca/DRE5000/JobBoard/g/"},
            [("POST", "recruiting.ultipro.ca/DRE5000/JobBoard/g/JobBoardView/LoadSearchResults",
              lambda url, **kw: jresp(payload=payload))])
        self.assert_contract(jobs)
        self.assertEqual(jobs[0]["location"],
                         "Düsseldorf, DEU; Calgary, AB, CAN; TOR - 74 Victoria St 8F")


class TestWorkday(AdapterTestCase):
    def _job(self, i, loc="Toronto"):
        return {"title": f"Job {i}", "externalPath": f"/job/{i}",
                "bulletFields": [f"R{i}"], "locationsText": loc,
                "postedOn": "Posted 5 Days Ago"}

    def test_pages_and_stops_on_total(self):
        def route(url, **kw):
            offset = kw["json"]["offset"]
            if offset == 0:
                return jresp(payload={"total": 25,
                                      "jobPostings": [self._job(i) for i in range(20)]})
            return jresp(payload={"total": 25,
                                  "jobPostings": [self._job(i) for i in range(20, 25)]})

        jobs, fake = self.run_adapter(
            workday, workday.fetch_workday,
            {"url": "https://acme.wd5.myworkdayjobs.com/en-US/External_Careers"},
            [("POST", "acme.wd5.myworkdayjobs.com/wday/cxs/acme/External_Careers/jobs", route)])
        self.assert_contract(jobs)
        self.assertEqual(len(jobs), 25)
        self.assertEqual(jobs[0]["id"], "acme:R0")
        self.assertEqual(jobs[0]["url"], "https://acme.wd5.myworkdayjobs.com/External_Careers/job/0")
        self.assertEqual(len([c for c in fake.calls if c[0] == "POST"]), 2)

    def test_myworkdaysite_job_url_keeps_recruiting_tenant(self):
        """A myworkdaysite.com job page lives under `recruiting/<tenant>/<site>`: without
        that part the URL returns a 500 (Magna, SS&C, GFL, Guidewire; 2026-12-20). It
        holds whether `tenant`/`site` are pinned (Magna) or read from the URL; the id
        doesn't use the URL, so seen.json is unaffected."""
        posting = {"title": "Intern", "externalPath": "/job/Aurora/Intern_R00274061/apply",
                   "bulletFields": ["R00274061"], "locationsText": "Aurora"}
        boards = {
            "pinned": {"url": "https://wd3.myworkdaysite.com/en-US/recruiting/magna/Magna",
                       "tenant": "magna", "site": "Magna"},
            "tenant pinned": {"url": "https://wd3.myworkdaysite.com/en-US/recruiting/magna/Magna",
                              "tenant": "magna"},
            "unpinned": {"url": "https://wd3.myworkdaysite.com/recruiting/magna/Magna"
                                "/details/Intern_R1?q=Intern"},
        }
        for label, board in boards.items():
            with self.subTest(label):
                jobs, _ = self.run_adapter(
                    workday, workday.fetch_workday, board,
                    [("POST", "https://wd3.myworkdaysite.com/wday/cxs/magna/Magna/jobs",
                      jresp(payload={"total": 1, "jobPostings": [posting]}))])
                self.assert_contract(jobs)
                self.assertEqual(jobs[0]["url"], "https://wd3.myworkdaysite.com/recruiting"
                                                 "/magna/Magna/job/Aurora/Intern_R00274061")
                self.assertEqual(jobs[0]["id"], "magna:R00274061")

    def test_fans_out_remaining_pages_in_offset_order(self):
        """Past page 0 the offsets are all computable from `total`, so they are
        issued in parallel — but the returned list must still read in offset order,
        and every page must be requested exactly once."""
        def route(url, **kw):
            offset = kw["json"]["offset"]
            return jresp(payload={"total": 100,
                                  "jobPostings": [self._job(i) for i
                                                  in range(offset, offset + 20)]})

        jobs, fake = self.run_adapter(
            workday, workday.fetch_workday,
            {"url": "https://acme.wd5.myworkdayjobs.com/en-US/External_Careers"},
            [("POST", "/wday/cxs/acme/External_Careers/jobs", route)])
        self.assert_contract(jobs)
        self.assertEqual([j["id"] for j in jobs], [f"acme:R{i}" for i in range(100)])
        self.assertEqual(sorted(c[2]["json"]["offset"] for c in fake.calls),
                         [0, 20, 40, 60, 80])

    def test_retries_429_instead_of_losing_the_board(self):
        """Workday throttles by pod, and a 429 used to cost the whole board. It is a
        "wait", not a failure — back off and retry."""
        seen = []

        def route(url, **kw):
            seen.append(kw["json"]["offset"])
            if len(seen) == 1:
                return jresp(status=429)
            return jresp(payload={"total": 1, "jobPostings": [self._job(0)]})

        jobs, fake = self.run_adapter(
            workday, workday.fetch_workday,
            {"url": "https://acme.wd5.myworkdayjobs.com/en-US/External_Careers"},
            [("POST", "/wday/cxs/acme/External_Careers/jobs", route)])
        self.assert_contract(jobs)
        self.assertEqual(seen, [0, 0])  # same offset re-requested, nothing consumed

    def test_429_gives_up_eventually(self):
        """A board that only ever 429s must surface the error, not retry forever."""
        with self.assertRaises(RuntimeError):  # FakeResponse.raise_for_status
            self.run_adapter(
                workday, workday.fetch_workday,
                {"url": "https://acme.wd5.myworkdayjobs.com/en-US/Careers"},
                [("POST", "/wday/cxs/", jresp(status=429))])

    def test_retry_after_header_sets_the_wait(self):
        """A numeric Retry-After is what the server asked for, so honour it over the
        default backoff — but a junk value must fall back, not crash."""
        waits = []

        def run(retry_after):
            waits.clear()
            responses = [jresp(status=429, headers={"Retry-After": retry_after}),
                         jresp(payload={"total": 1, "jobPostings": [self._job(0)]})]
            fake = FakeRequests([("POST", "/wday/cxs/", lambda u, **kw: responses.pop(0))])
            with mock.patch.object(workday, "HTTP", fake), \
                 mock.patch("time.sleep", lambda s: waits.append(s)):
                workday.fetch_workday(
                    {"url": "https://acme.wd5.myworkdayjobs.com/en-US/Careers"})

        run("7")
        self.assertEqual(waits, [7.0])
        run("Wed, 21 Oct 2026 07:28:00 GMT")  # HTTP-date form — not parsed
        self.assertEqual(waits, [workday._BACKOFF])

    def test_pod_is_the_pool_key(self):
        """Two tenants on one pod share a rate limit, so they must share a pool —
        and the tenant-less myworkdaysite.com form must not key on its own pod label."""
        self.assertEqual(workday._pod("acme.wd5.myworkdayjobs.com"),
                         workday._pod("other.wd5.myworkdayjobs.com"))
        self.assertNotEqual(workday._pod("acme.wd5.myworkdayjobs.com"),
                            workday._pod("acme.wd3.myworkdayjobs.com"))
        self.assertEqual(workday._pod("wd3.myworkdaysite.com"), "wd3.myworkdaysite.com")

    def test_page_failure_fails_the_board(self):
        """A failure on any page must surface, not silently return a partial board —
        the fan-out has already fetched the later pages by the time it is raised."""
        def route(url, **kw):
            if kw["json"]["offset"] == 40:
                return jresp(status=500)
            return jresp(payload={"total": 100, "jobPostings": [self._job(0)]})

        with self.assertRaises(RuntimeError):  # FakeResponse.raise_for_status
            self.run_adapter(
                workday, workday.fetch_workday,
                {"url": "https://acme.wd5.myworkdayjobs.com/en-US/External_Careers"},
                [("POST", "/wday/cxs/acme/External_Careers/jobs", route)])

    def test_empty_first_page_issues_no_fan_out(self):
        """An empty page 0 means nothing to page through, whatever `total` claims."""
        jobs, fake = self.run_adapter(
            workday, workday.fetch_workday,
            {"url": "https://acme.wd5.myworkdayjobs.com/en-US/External_Careers"},
            [("POST", "/wday/cxs/acme/External_Careers/jobs",
              jresp(payload={"total": 100, "jobPostings": []}))])
        self.assertEqual(jobs, [])
        self.assertEqual(len(fake.calls), 1)

    def test_resolve_multi_location_expands_placeholder(self):
        list_payload = {"total": 1, "jobPostings": [self._job(0, loc="3 Locations")]}
        detail_payload = {"jobPostingInfo": {"location": "Toronto",
                                             "additionalLocations": ["Montreal", "Vancouver"]}}
        jobs, _ = self.run_adapter(
            workday, workday.fetch_workday,
            {"url": "https://acme.wd5.myworkdayjobs.com/en-US/External_Careers",
             "resolve_multi_location": True},
            [("POST", "/wday/cxs/acme/External_Careers/jobs", jresp(payload=list_payload)),
             ("GET", "/wday/cxs/acme/External_Careers/job/0", jresp(payload=detail_payload))])
        self.assertEqual(jobs[0]["location"], "Toronto, Montreal, Vancouver")

    def _multi_loc_rules(self):
        list_payload = {"total": 1, "jobPostings": [self._job(0, loc="3 Locations")]}
        detail_payload = {"jobPostingInfo": {"location": "Toronto",
                                             "additionalLocations": ["Montreal", "Vancouver"]}}
        return [("POST", "/wday/cxs/acme/External_Careers/jobs", jresp(payload=list_payload)),
                ("GET", "/wday/cxs/acme/External_Careers/job/0", jresp(payload=detail_payload))]

    def test_title_prefilter_skips_detail_fetch(self):
        """Resolving "N Locations" costs a request per posting. A title that can't
        pass jobwatch's filter is dropped whatever its location turns out to be, so
        the adapter must not spend that request — it keeps the placeholder instead."""
        jobs, fake = self.run_adapter(
            workday, workday.fetch_workday,
            {"url": "https://acme.wd5.myworkdayjobs.com/en-US/External_Careers",
             "resolve_multi_location": True, "title_ok": lambda t: False},
            self._multi_loc_rules())
        self.assertEqual(jobs[0]["location"], "3 Locations")  # left unresolved
        self.assertEqual([c for c in fake.calls if c[0] == "GET"], [],
                         "no detail fetch may happen for a title that can't match")

    def test_title_prefilter_true_still_resolves(self):
        """The mirror of the above — guards against the prefilter wired backwards."""
        jobs, fake = self.run_adapter(
            workday, workday.fetch_workday,
            {"url": "https://acme.wd5.myworkdayjobs.com/en-US/External_Careers",
             "resolve_multi_location": True, "title_ok": lambda t: True},
            self._multi_loc_rules())
        self.assertEqual(jobs[0]["location"], "Toronto, Montreal, Vancouver")
        self.assertEqual(len([c for c in fake.calls if c[0] == "GET"]), 1)

    def _blank_loc_rules(self, *detail):
        """Parsons/Thomson Reuters/Accenture list view: no `locationsText` key at all,
        the location only appears as an unlabelled bullet. `detail` are the detail
        endpoint's successive responses."""
        posting = {"title": "Software Engineer Co-Op", "externalPath": "/job/0",
                   "bulletFields": ["US - VA, Centreville", "R189183"]}
        list_payload = {"total": 1, "jobPostings": [posting]}
        detail = list(detail) or [jresp(payload={"jobPostingInfo": {
            "location": "Toronto", "additionalLocations": ["Montreal"]}})]
        return [("POST", "/wday/cxs/acme/External_Careers/jobs", jresp(payload=list_payload)),
                ("GET", "/wday/cxs/acme/External_Careers/job/0", lambda u, **kw: detail.pop(0))]

    def test_blank_location_resolved_from_detail(self):
        """A tenant whose list view omits `locationsText` left every job blank, and
        `matches()` dropped a blank location, so the whole board was silently lost. The
        detail endpoint is authoritative; resolve from it even with the multi-location
        knob off, since a blank (unlike "3 Locations") can't be location-filtered."""
        jobs, fake = self.run_adapter(
            workday, workday.fetch_workday,
            {"url": "https://acme.wd5.myworkdayjobs.com/en-US/External_Careers"},
            self._blank_loc_rules())
        self.assertEqual(jobs[0]["location"], "Toronto, Montreal")
        self.assertEqual(len([c for c in fake.calls if c[0] == "GET"]), 1)

    def test_blank_location_title_prefilter_skips_detail_fetch(self):
        """Every job on such a board is blank, so the title hint is what keeps this
        to a handful of requests instead of one per posting."""
        jobs, fake = self.run_adapter(
            workday, workday.fetch_workday,
            {"url": "https://acme.wd5.myworkdayjobs.com/en-US/External_Careers",
             "title_ok": lambda t: False},
            self._blank_loc_rules())
        self.assertEqual(jobs[0]["location"], "")
        self.assertEqual([c for c in fake.calls if c[0] == "GET"], [])

    def test_detail_lookup_retries_429(self):
        """Detail lookups share the pod's rate limit; a 429 used to fall back to the
        placeholder (or blank) silently, re-creating the very loss being fixed."""
        jobs, fake = self.run_adapter(
            workday, workday.fetch_workday,
            {"url": "https://acme.wd5.myworkdayjobs.com/en-US/External_Careers"},
            self._blank_loc_rules(
                jresp(status=429),
                jresp(payload={"jobPostingInfo": {"location": "Toronto"}})))
        self.assertEqual(jobs[0]["location"], "Toronto")
        self.assertEqual(len([c for c in fake.calls if c[0] == "GET"]), 2)

    def test_failed_detail_lookup_keeps_the_job(self):
        """A detail endpoint that never recovers costs that job its location, not
        the board: the job is still returned, blank, after the retries run out."""
        jobs, fake = self.run_adapter(
            workday, workday.fetch_workday,
            {"url": "https://acme.wd5.myworkdayjobs.com/en-US/External_Careers"},
            self._blank_loc_rules(*[jresp(status=429)] * workday._MAX_ATTEMPTS))
        self.assert_contract(jobs)
        self.assertEqual(jobs[0]["location"], "")
        self.assertEqual(len([c for c in fake.calls if c[0] == "GET"]),
                         workday._MAX_ATTEMPTS)

    def test_null_title_and_posted_do_not_sink_the_board(self):
        """A JSON null defeats a `.get(key, "")` default (Greenhouse lost Later's
        board that way). One null title or postedOn must not cost ~300 boards'
        worth of exposure: the posting normalizes to "" and the rest still come back."""
        postings = [self._job(0), self._job(1), self._job(2)]
        postings[0]["title"] = None
        postings[1]["postedOn"] = None
        jobs, fake = self.run_adapter(
            workday, workday.fetch_workday,
            {"url": "https://acme.wd5.myworkdayjobs.com/en-US/External_Careers"},
            [("POST", "/wday/cxs/acme/External_Careers/jobs",
              jresp(payload={"total": 3, "jobPostings": postings}))])
        self.assert_contract(jobs)
        self.assertEqual([j["id"] for j in jobs], ["acme:R0", "acme:R1", "acme:R2"])
        self.assertEqual([j["title"] for j in jobs], ["", "Job 1", "Job 2"])
        self.assertEqual([j["posted"] for j in jobs],
                         ["Posted 5 Days Ago", "", "Posted 5 Days Ago"])

    def test_null_external_path_keys_on_the_bullet(self):
        """A null externalPath used to raise in `_job_key` and cost the board. The
        posting keeps its requisition-id bullet as its key and falls back to the
        board URL for its link."""
        postings = [self._job(0), self._job(1), self._job(2)]
        postings[0]["externalPath"] = None
        board_url = "https://acme.wd5.myworkdayjobs.com/en-US/External_Careers"
        jobs, _ = self.run_adapter(
            workday, workday.fetch_workday, {"url": board_url},
            [("POST", "/wday/cxs/acme/External_Careers/jobs",
              jresp(payload={"total": 3, "jobPostings": postings}))])
        self.assert_contract(jobs)
        self.assertEqual([j["id"] for j in jobs], ["acme:R0", "acme:R1", "acme:R2"])
        self.assertEqual(jobs[0]["url"], board_url)
        self.assertEqual(jobs[1]["url"],
                         "https://acme.wd5.myworkdayjobs.com/External_Careers/job/1")

    def test_null_external_path_location_first_bullets_stay_distinct(self):
        """Without a path nothing names the req-id bullet, and Parsons lists the
        city first: keying on the first bullet would give every posting in that
        city one id. Key on all the bullets instead."""
        postings = [self._job(0), self._job(1)]
        for p, req in zip(postings, ("R188489", "R188490")):
            p["externalPath"] = None
            p["bulletFields"] = ["SA - Riyadh", req]
        jobs, _ = self.run_adapter(
            workday, workday.fetch_workday,
            {"url": "https://acme.wd5.myworkdayjobs.com/en-US/External_Careers"},
            [("POST", "/wday/cxs/acme/External_Careers/jobs",
              jresp(payload={"total": 2, "jobPostings": postings}))])
        self.assert_contract(jobs)
        self.assertEqual([j["id"] for j in jobs],
                         ["acme:SA - Riyadh|R188489", "acme:SA - Riyadh|R188490"])

    def test_pathless_bulletless_postings_key_on_title_and_location(self):
        """With neither a path nor bullets the key used to be "None" or "", one id
        for every such posting, so seen.json hid all but the first. Key them on
        title and location instead; a posting with a path keeps its path."""
        postings = [self._job(0), self._job(1, loc="Montreal"), self._job(2)]
        postings[0]["externalPath"] = None
        del postings[1]["externalPath"]
        for p in postings:
            del p["bulletFields"]
        jobs, _ = self.run_adapter(
            workday, workday.fetch_workday,
            {"url": "https://acme.wd5.myworkdayjobs.com/en-US/External_Careers"},
            [("POST", "/wday/cxs/acme/External_Careers/jobs",
              jresp(payload={"total": 3, "jobPostings": postings}))])
        self.assert_contract(jobs)
        self.assertEqual([j["id"] for j in jobs],
                         ["acme:Job 0|Toronto", "acme:Job 1|Montreal", "acme:/job/2"])

    def test_null_bullet_beside_req_id_keys_on_the_req_id(self):
        """A null in bulletFields used to raise on `.strip()` in `_job_key` and
        cost the board. The req-id bullet the path names is still the key."""
        postings = [self._job(0), self._job(1), self._job(2)]
        postings[0]["externalPath"] = "/job/Toronto/Engineer_R123"
        postings[0]["bulletFields"] = [None, "R123"]
        jobs, _ = self.run_adapter(
            workday, workday.fetch_workday,
            {"url": "https://acme.wd5.myworkdayjobs.com/en-US/External_Careers"},
            [("POST", "/wday/cxs/acme/External_Careers/jobs",
              jresp(payload={"total": 3, "jobPostings": postings}))])
        self.assert_contract(jobs)
        self.assertEqual([j["id"] for j in jobs], ["acme:R123", "acme:R1", "acme:R2"])

    def test_null_first_bullet_is_skipped_by_the_fallback(self):
        """When no bullet matches the path's tail the key falls back to the first
        bullet; a null there made every such posting "<tenant>:None"."""
        ids = self._ids(
            {"title": "Intern", "externalPath": "/job/Toronto/Intern_X1",
             "bulletFields": [None, "R9"]},
            {"title": "Analyst", "externalPath": "/job/Toronto/Analyst_X2",
             "bulletFields": [None, "R10"]})
        self.assertEqual(ids, ["acme:R9", "acme:R10"])

    def test_pathless_posting_joins_only_its_non_null_bullets(self):
        """Without a path the key joins all the bullets; a null used to raise
        in the join and cost the board."""
        postings = [self._job(0), self._job(1)]
        postings[0]["externalPath"] = None
        postings[0]["bulletFields"] = [None, "SA - Riyadh", "R1"]
        jobs, _ = self.run_adapter(
            workday, workday.fetch_workday,
            {"url": "https://acme.wd5.myworkdayjobs.com/en-US/External_Careers"},
            [("POST", "/wday/cxs/acme/External_Careers/jobs",
              jresp(payload={"total": 2, "jobPostings": postings}))])
        self.assert_contract(jobs)
        self.assertEqual([j["id"] for j in jobs], ["acme:SA - Riyadh|R1", "acme:R1"])

    def test_all_null_bullets_key_as_if_there_were_none(self):
        """Bullets that are all null key like no bullets: on the path, or on
        title and location when there is no path either."""
        postings = [self._job(0), self._job(1, loc="Montreal")]
        postings[0]["bulletFields"] = [None]
        postings[1]["externalPath"] = None
        postings[1]["bulletFields"] = [None, None]
        jobs, _ = self.run_adapter(
            workday, workday.fetch_workday,
            {"url": "https://acme.wd5.myworkdayjobs.com/en-US/External_Careers"},
            [("POST", "/wday/cxs/acme/External_Careers/jobs",
              jresp(payload={"total": 2, "jobPostings": postings}))])
        self.assert_contract(jobs)
        self.assertEqual([j["id"] for j in jobs], ["acme:/job/0", "acme:Job 1|Montreal"])

    def test_null_detail_location_keeps_the_additional_ones(self):
        """A null primary location in the detail used to raise inside the lookup,
        whose catch-all then threw away the additional locations too."""
        jobs, _ = self.run_adapter(
            workday, workday.fetch_workday,
            {"url": "https://acme.wd5.myworkdayjobs.com/en-US/External_Careers"},
            self._blank_loc_rules(jresp(payload={"jobPostingInfo": {
                "location": None, "additionalLocations": ["Montreal", None]}})))
        self.assert_contract(jobs)
        self.assertEqual(jobs[0]["location"], "Montreal")

    def test_null_additional_locations_keeps_the_primary(self):
        jobs, _ = self.run_adapter(
            workday, workday.fetch_workday,
            {"url": "https://acme.wd5.myworkdayjobs.com/en-US/External_Careers"},
            self._blank_loc_rules(jresp(payload={"jobPostingInfo": {
                "location": "Toronto", "additionalLocations": None}})))
        self.assertEqual(jobs[0]["location"], "Toronto")

    def test_null_posting_info_leaves_location_blank(self):
        jobs, _ = self.run_adapter(
            workday, workday.fetch_workday,
            {"url": "https://acme.wd5.myworkdayjobs.com/en-US/External_Careers"},
            self._blank_loc_rules(jresp(payload={"jobPostingInfo": None})))
        self.assert_contract(jobs)
        self.assertEqual(jobs[0]["location"], "")

    _NORTH_YORK = {"descriptor": "North York",
                   "country": {"descriptor": "Canada", "alpha2Code": "CA"}}

    def _blank_detail(self, info):
        """Run the blank-list-location board with `info` as the detail's posting
        info (on top of a blank `location` and null `additionalLocations`)."""
        jobs, _ = self.run_adapter(
            workday, workday.fetch_workday,
            {"url": "https://acme.wd5.myworkdayjobs.com/en-US/External_Careers"},
            self._blank_loc_rules(jresp(payload={"jobPostingInfo": {
                "location": "", "additionalLocations": None, **info}})))
        self.assert_contract(jobs)
        return jobs[0]

    def test_blank_detail_location_falls_back_to_requisition_location(self):
        """Ryan R0020806: no `locationsText`, and the detail's `location` is "" with
        null `additionalLocations`; only `jobRequisitionLocation` names the office.
        The blank location made `matches()` drop the posting."""
        job = self._blank_detail({"jobRequisitionLocation": self._NORTH_YORK})
        self.assertEqual(job["location"], "North York, Canada")
        # The id the pre-fix code gave this posting (`/job/0` names no req id, so
        # the first bullet keys it); the detail lookup must not move it.
        self.assertEqual(job["id"], "acme:US - VA, Centreville")

    def test_requisition_location_without_country_gives_the_descriptor(self):
        for req in ({"descriptor": "North York", "country": None},
                    {"descriptor": "North York"}):
            with self.subTest(req=req):
                job = self._blank_detail({"jobRequisitionLocation": req})
                self.assertEqual(job["location"], "North York")

    def test_no_requisition_location_stays_blank(self):
        for info in ({"jobRequisitionLocation": None}, {}):
            with self.subTest(info=info):
                self.assertEqual(self._blank_detail(info)["location"], "")

    def test_detail_location_wins_over_requisition_location(self):
        for info, want in (({"location": "Toronto"}, "Toronto"),
                           ({"additionalLocations": ["Montreal"]}, "Montreal")):
            with self.subTest(info=info):
                job = self._blank_detail({**info, "jobRequisitionLocation": self._NORTH_YORK})
                self.assertEqual(job["location"], want)

    def test_requisition_location_skipped_for_a_listed_placeholder(self):
        """The fallback is for a blank list location only: a posting listed as
        "3 Locations" already has a value, so it comes out unchanged."""
        list_payload = {"total": 1, "jobPostings": [self._job(0, loc="3 Locations")]}
        detail_payload = {"jobPostingInfo": {
            "location": "", "additionalLocations": None,
            "jobRequisitionLocation": self._NORTH_YORK}}
        jobs, _ = self.run_adapter(
            workday, workday.fetch_workday,
            {"url": "https://acme.wd5.myworkdayjobs.com/en-US/External_Careers",
             "resolve_multi_location": True},
            [("POST", "/wday/cxs/acme/External_Careers/jobs", jresp(payload=list_payload)),
             ("GET", "/wday/cxs/acme/External_Careers/job/0", jresp(payload=detail_payload))])
        self.assertEqual(jobs[0]["location"], "3 Locations")

    def test_myworkdaysite_tenant_derivation(self):
        payload = {"total": 1, "jobPostings": [self._job(0)]}
        jobs, _ = self.run_adapter(
            workday, workday.fetch_workday,
            {"url": "https://wd3.myworkdaysite.com/en-US/recruiting/gflenv/Careers"},
            [("POST", "wd3.myworkdaysite.com/wday/cxs/gflenv/Careers/jobs", jresp(payload=payload))])
        self.assertEqual(jobs[0]["id"], "gflenv:R0")  # tenant from recruiting/<tenant>

    def test_underscore_tenant_retried_after_422(self):
        """Tenant "vhr_genband" is served from vhr-genband.wd1… — the hyphenated name
        the hostname yields is rejected, so the adapter retries with underscores."""
        payload = {"total": 1, "jobPostings": [self._job(0)]}
        jobs, fake = self.run_adapter(
            workday, workday.fetch_workday,
            {"url": "https://vhr-genband.wd1.myworkdayjobs.com/en-US/ribboncareers"},
            [("POST", "/wday/cxs/vhr_genband/ribboncareers/jobs", jresp(payload=payload)),
             ("POST", "/wday/cxs/vhr-genband/ribboncareers/jobs", jresp(status=422))])
        self.assert_contract(jobs)
        self.assertEqual(jobs[0]["id"], "vhr_genband:R0")  # id keyed on real tenant
        self.assertEqual([c[1].split("/wday")[1] for c in fake.calls],
                         ["/cxs/vhr-genband/ribboncareers/jobs",
                          "/cxs/vhr_genband/ribboncareers/jobs"])

    def test_underscore_retry_is_one_shot(self):
        """A tenant that 422s under both spellings must surface the error, not loop."""
        with self.assertRaises(RuntimeError):  # FakeResponse.raise_for_status
            self.run_adapter(
                workday, workday.fetch_workday,
                {"url": "https://a-b.wd5.myworkdayjobs.com/en-US/Careers"},
                [("POST", "/wday/cxs/", jresp(status=422))])

    def test_pinned_tenant_is_not_rewritten(self):
        """An explicit tenant is literal — a hyphen in it is the real name."""
        payload = {"total": 1, "jobPostings": [self._job(0)]}
        # The underscore spelling would succeed — so a retry would mask the error.
        with self.assertRaises(RuntimeError):
            self.run_adapter(
                workday, workday.fetch_workday,
                {"url": "https://acme.wd5.myworkdayjobs.com/en-US/Careers",
                 "tenant": "acme-emea"},
                [("POST", "/wday/cxs/acme-emea/Careers/jobs", jresp(status=422)),
                 ("POST", "/wday/cxs/acme_emea/Careers/jobs", jresp(payload=payload))])

    def test_apply_suffix_stripped_from_url(self):
        """Workday externalPath often ends with /apply — the output URL should not."""
        job = {"title": "Intern", "externalPath": "/job/Toronto/Title_R-1/apply",
               "bulletFields": ["R-1"], "locationsText": "Toronto",
               "postedOn": "Posted Today"}
        payload = {"total": 1, "jobPostings": [job]}
        jobs, _ = self.run_adapter(
            workday, workday.fetch_workday,
            {"url": "https://acme.wd5.myworkdayjobs.com/en-US/Careers"},
            [("POST", "/wday/cxs/acme/Careers/jobs", jresp(payload=payload))])
        self.assertFalse(jobs[0]["url"].endswith("/apply"))
        self.assertEqual(jobs[0]["url"],
                         "https://acme.wd5.myworkdayjobs.com/Careers/job/Toronto/Title_R-1")

    def _ids(self, *postings):
        """Ids for list-view postings (real shapes, no detail lookups)."""
        payload = {"total": len(postings), "jobPostings": list(postings)}
        jobs, _ = self.run_adapter(
            workday, workday.fetch_workday,
            {"url": "https://acme.wd5.myworkdayjobs.com/en-US/Careers",
             "title_ok": lambda t: False},
            [("POST", "/wday/cxs/acme/Careers/jobs", jresp(payload=payload))])
        self.assert_contract(jobs)
        return [j["id"] for j in jobs]

    def test_location_first_bullet_gives_distinct_ids(self):
        """Parsons lists the location before the req id, so every posting in one
        city shared an id and all but the first match were hidden for good."""
        ids = self._ids(
            {"title": "BIM Engineer",
             "externalPath": "/job/SA---Riyadh/BIM-Engineer_R188489",
             "bulletFields": ["SA - Riyadh", "R188489"]},
            {"title": "Planning Engineer",
             "externalPath": "/job/SA---Riyadh/Planning-Engineer_R188102",
             "bulletFields": ["SA - Riyadh", "R188102"]})
        self.assertEqual(ids, ["acme:R188489", "acme:R188102"])

    def test_label_first_bullet_with_repost_suffix(self):
        """Intel leads every posting with "Spotlight Job"; a reposted job's path
        carries `-1` after the req id, which the bullet does not."""
        ids = self._ids(
            {"title": "3DIC Device Development Engineer",
             "externalPath": "/job/US-Oregon-Hillsboro/"
                             "XMLNAME-3DIC-Device-Development-Engineer_JR0289044-1",
             "bulletFields": ["Spotlight Job", "JR0289044"]},
            {"title": "Senior Staff Foundry Customer Engineer",
             "externalPath": "/job/US-Oregon-Hillsboro/"
                             "Senior-Staff-Foundry-Customer-Engineer_JR0289642",
             "bulletFields": ["Spotlight Job", "JR0289642"]})
        self.assertEqual(ids, ["acme:JR0289044", "acme:JR0289642"])

    def test_req_id_first_with_repost_suffix_keeps_its_id(self):
        """Accenture already leads with the req id; an exact match against the
        path's `_R00344639-1` would miss it and change a working id."""
        ids = self._ids(
            {"title": "AI/ML Computational Scientist",
             "externalPath": "/job/Riga/LLM-GenAI-engineer_R00344639-1",
             "bulletFields": ["R00344639", "Riga"]})
        self.assertEqual(ids, ["acme:R00344639"])

    def test_hyphenated_req_id_kept_whole(self):
        """AtkinsRealis ids contain a hyphen; stripping a `-<digits>` suffix from
        the path would turn `R-173375` into `R` and match nothing. Its real list
        view has the id as the only bullet, where the fallback would hide that, so
        a Parsons-style location bullet is put in front of it."""
        ids = self._ids(
            {"title": "Administrator",
             "externalPath": "/job/KR5-Seolleung-ro-93-gil/Administrator_R-173375",
             "bulletFields": ["R-173375"]},
            {"title": "Administrator",
             "externalPath": "/job/KR5-Seolleung-ro-93-gil/Administrator_R-173375",
             "bulletFields": ["KR.5 Seolleung-ro 93-gil", "R-173375"]})
        self.assertEqual(ids, ["acme:R-173375", "acme:R-173375"])

    def test_city_bullet_in_path_slug_is_not_the_id(self):
        """Thomson Reuters' path slug repeats the city ("Eagan"), so a bullet must
        match the trailing req id, not merely appear somewhere in the path."""
        ids = self._ids(
            {"title": "Sr. Account Executive",
             "externalPath": "/job/United-States-of-America-Eagan-Minnesota/"
                             "Sr-Account-Executive_JREQ205776",
             "bulletFields": ["Eagan", "Minnesota", "JREQ205776"]})
        self.assertEqual(ids, ["acme:JREQ205776"])

    def test_no_bullets_keys_on_whole_path(self):
        """Postings without `bulletFields` keep their existing id: the full path."""
        ids = self._ids({"title": "Intern",
                         "externalPath": "/job/Toronto/Intern_R1/apply"})
        self.assertEqual(ids, ["acme:/job/Toronto/Intern_R1/apply"])

    def test_missing_site_raises(self):
        with self.assertRaises(ValueError):
            self.run_adapter(
                workday, workday.fetch_workday,
                {"url": "https://acme.wd5.myworkdayjobs.com/"}, [])


class TestWorkdayDescribe(AdapterTestCase):
    """The inbox's description hook reads the job detail endpoint the adapter already
    uses for locations: its `jobDescription` is HTML, where the job page's JobPosting
    text comes flattened (2026-12-20)."""

    DETAIL = {"jobPostingInfo": {
        "title": "Data Intern", "location": "Toronto",
        "jobDescription": "<p></p><h2>About</h2><p>Build things &amp; ship.</p>"
                          "<ul><li>Python</li><li>SQL</li></ul>"}}

    def job(self, board, external_path="/job/Toronto/Data-Intern_R1"):
        """A job as fetch_workday builds it for `board`."""
        posting = {"title": "Data Intern", "externalPath": external_path,
                   "bulletFields": ["R1"], "locationsText": "Toronto"}
        [job], _ = self.run_adapter(
            workday, workday.fetch_workday, board,
            [("POST", "/jobs", jresp(payload={"total": 1, "jobPostings": [posting]}))])
        return job

    def describe(self, job, board, rules):
        with fakehttp.offline(workday, rules) as fake:
            return workday.describe(job, board), fake

    def test_description_from_the_detail_endpoint(self):
        board = {"url": "https://acme.wd5.myworkdayjobs.com/en-US/External_Careers"}
        text, fake = self.describe(self.job(board), board, [
            ("GET", "https://acme.wd5.myworkdayjobs.com/wday/cxs/acme/External_Careers"
                    "/job/Toronto/Data-Intern_R1", jresp(payload=self.DETAIL))])
        self.assertEqual(text, "About\n\nBuild things & ship.\n\n- Python\n- SQL")
        self.assertEqual(len(fake.calls), 1)

    def test_myworkdaysite_board(self):
        """The job URL keeps `recruiting/<tenant>/` (#160), but the endpoint doesn't
        take it: the job's path is what follows `recruiting/<tenant>/<site>`."""
        boards = {
            "pinned": {"url": "https://wd3.myworkdaysite.com/en-US/recruiting/magna/Magna",
                       "tenant": "magna", "site": "Magna"},  # as config.json pins it
            "unpinned": {"url": "https://wd3.myworkdaysite.com/en-US/recruiting/magna/Magna"},
        }
        for label, board in boards.items():
            with self.subTest(label):
                text, fake = self.describe(self.job(board), board, [
                    ("GET", "https://wd3.myworkdaysite.com/wday/cxs/magna/Magna"
                            "/job/Toronto/Data-Intern_R1", jresp(payload=self.DETAIL))])
                self.assertTrue(text.startswith("About"))
                self.assertEqual(len(fake.calls), 1)

    def test_tenant_the_list_fetch_settled_on(self):
        """A hyphenated host label may only work as the underscored tenant: the list
        fetch retries with it, and the job id keeps the one that worked."""
        board = {"url": "https://vhr-genband.wd1.myworkdayjobs.com/Careers"}
        posting = {"title": "Data Intern", "externalPath": "/job/X_R1", "bulletFields": ["R1"],
                   "locationsText": "Toronto"}
        [job], _ = self.run_adapter(workday, workday.fetch_workday, board, [
            ("POST", "/cxs/vhr-genband/", jresp(status=404)),
            ("POST", "/cxs/vhr_genband/", jresp(payload={"total": 1, "jobPostings": [posting]}))])
        text, _ = self.describe(job, board, [
            ("GET", "/wday/cxs/vhr_genband/Careers/job/X_R1", jresp(payload=self.DETAIL))])
        self.assertTrue(text.startswith("About"))

    def test_job_without_a_path_is_blank_without_a_request(self):
        for url in ["https://acme.wd5.myworkdayjobs.com/en-US/External_Careers",
                    "https://acme.wd5.myworkdayjobs.com/External_Careers/",
                    "https://wd3.myworkdaysite.com/en-US/recruiting/magna/Magna"]:
            with self.subTest(url=url):
                job = self.job({"url": url}, external_path=None)
                text, fake = self.describe(job, {"url": url}, [])
                self.assertEqual((text, fake.calls), ("", []))

    def test_no_description_is_blank(self):
        board = {"url": "https://acme.wd5.myworkdayjobs.com/External_Careers"}
        for payload in [{"jobPostingInfo": {"title": "x"}}, {"jobPostingInfo": None}, {}]:
            with self.subTest(payload=payload):
                text, _ = self.describe(self.job(board), board,
                                        [("GET", "/job/", jresp(payload=payload))])
                self.assertEqual(text, "")

    def test_failing_response_raises(self):
        """The inbox step treats a raised error as "not fetched"."""
        board = {"url": "https://acme.wd5.myworkdayjobs.com/External_Careers"}
        with self.assertRaises(RuntimeError):  # FakeResponse.raise_for_status
            self.describe(self.job(board), board, [("GET", "/job/", jresp(status=404))])

    def test_picked_job_file_holds_the_description(self):
        """Through the inbox step's own lookup: jobwatch.describe_job finds the hook."""
        board = {"type": "workday", "name": "Acme",
                 "url": "https://acme.wd5.myworkdayjobs.com/External_Careers"}
        job = self.job(board)
        with tempfile.TemporaryDirectory() as folder, fakehttp.offline(
                workday, [("GET", "/job/", jresp(payload=self.DETAIL))]):
            [written] = inbox.send([job], "1", folder, lambda j: jobwatch.describe_job(j, board))
            content = written.path.read_text(encoding="utf-8")
        self.assertTrue(written.described)
        self.assertTrue(content.endswith("\n\nAbout\n\nBuild things & ship.\n\n- Python\n- SQL\n"))


class TestWorkdayCap(AdapterTestCase):
    """Workday serves at most 2000 postings per query: `total` reports 2000 and
    any offset past it returns page 0 again (seen on Accenture, 2026-12-08). The
    only way past the cap is to narrow the query with `appliedFacets` until each
    slice is under it, then merge the slices."""

    URL = "https://acme.wd5.myworkdayjobs.com/en-US/Careers"
    CAP = 2000

    def _server(self, postings, location=None):
        """A fake capped Workday endpoint. `postings` are (number, {facet: [value
        ids]}) pairs; a facet a posting lacks is simply absent from its dict.
        `location` maps a posting number to a country id, served the way real
        tenants do: a top-level `locationCountry` facet and a nested group."""
        location = location or {}

        def facets_of(n, f):
            return dict(f, **({"locationCountry": [location[n]]} if n in location else {}))

        rows = [(n, facets_of(n, f)) for n, f in postings]
        params = sorted({p for _, f in rows for p in f})

        def hit(f, applied):
            return all(set(f.get(p, ())) & set(ids) for p, ids in applied.items())

        cache = {}

        def route(url, **kw):
            body = kw["json"]
            key = json.dumps(body["appliedFacets"], sort_keys=True)
            if key not in cache:  # every page of a slice shares its match and facets
                cache[key] = query(body["appliedFacets"])
            match, facets = cache[key]
            offset = body["offset"] if body["offset"] < self.CAP else 0  # the wrap
            page = match[offset:offset + body["limit"]]
            return jresp(payload={"total": min(len(match), self.CAP), "facets": facets,
                                  "jobPostings": [self._posting(n) for n, _ in page]})

        def query(applied):
            match = [(n, f) for n, f in rows if hit(f, applied)]
            facets = []
            for p in params:
                # Disjunctive counts: a facet's own selection doesn't narrow it.
                others = {k: v for k, v in applied.items() if k != p}
                counts = {}
                for _, f in rows:
                    if hit(f, others):
                        for v in f.get(p, ()):
                            counts[v] = counts.get(v, 0) + 1
                values = [{"descriptor": v, "id": v, "count": c}
                          for v, c in sorted(counts.items(), key=lambda kv: -kv[1])][:55]
                facet = {"facetParameter": p, "descriptor": p, "values": values}
                if p == "locationCountry":
                    facets.append(dict(facet, descriptor="Country"))
                    facet = {"facetParameter": "locationMainGroup",
                             "values": [dict(facet, descriptor="Country")]}
                facets.append(facet)
            return match, facets
        return route

    @staticmethod
    def _posting(n):
        return {"title": f"Job {n}", "externalPath": f"/job/Toronto/Job_R{n}",
                "bulletFields": [f"R{n}"], "locationsText": "Toronto",
                "postedOn": "Posted Today"}

    def _fetch(self, route):
        jobs, fake = self.run_adapter(
            workday, workday.fetch_workday, {"url": self.URL},
            [("POST", "/wday/cxs/acme/Careers/jobs", route)])
        return jobs, [c[2]["json"] for c in fake.calls if c[0] == "POST"]

    def _assert_all_once(self, jobs, n):
        self.assert_contract(jobs)
        self.assertEqual(sorted(j["id"] for j in jobs), sorted(f"acme:R{i}" for i in range(n)))

    def test_capped_board_is_split_on_a_facet(self):
        """2500 postings across two job families: the board alone reports 2000 and
        wraps, but each family is under the cap, so both together reach all 2500."""
        postings = [(i, {"jobFamilyGroup": ["eng" if i % 2 else "ops"]}) for i in range(2500)]
        jobs, bodies = self._fetch(self._server(postings))
        self._assert_all_once(jobs, 2500)
        self.assertTrue(all(b["offset"] < self.CAP for b in bodies),
                        "an offset past the cap only re-reads page 0")

    def test_empty_rows_on_a_capped_board_cost_no_posting(self):
        """Merging the slices read each row as a posting, so one null row failed the
        board. Empty rows are dropped there, as they are on a board under the cap."""
        postings = [(i, {"jobFamilyGroup": ["eng" if i % 2 else "ops"]}) for i in range(2500)]
        route = self._server(postings)

        def with_empty_rows(url, **kw):
            payload = route(url, **kw).json()
            return jresp(payload={**payload,
                                  "jobPostings": [None, "", [], False, *payload["jobPostings"]]})

        jobs, _ = self._fetch(with_empty_rows)
        self._assert_all_once(jobs, 2500)

    def test_board_under_the_cap_sends_todays_requests(self):
        """1999 postings is one unfaceted query, paged as before: a board under
        the cap must cost nothing extra, even though facets are on offer."""
        postings = [(i, {"jobFamilyGroup": ["eng" if i % 2 else "ops"]}) for i in range(1999)]
        jobs, bodies = self._fetch(self._server(postings))
        self._assert_all_once(jobs, 1999)
        self.assertEqual(sorted((b["offset"], b["appliedFacets"] == {}) for b in bodies),
                         [(off, True) for off in range(0, 1999, 20)])

    def test_slice_still_at_the_cap_is_split_again(self):
        """One family holds 3000 postings, so its slice reports 2000 too; it is
        split again on the next facet rather than read only to its own cap."""
        postings = [(i, {"jobFamilyGroup": ["eng" if i < 3000 else "ops"],
                         "timeType": ["full" if i % 2 else "part"]}) for i in range(4000)]
        jobs, bodies = self._fetch(self._server(postings))
        self._assert_all_once(jobs, 4000)
        self.assertIn({"jobFamilyGroup": ["eng"], "timeType": ["full"]},
                      [b["appliedFacets"] for b in bodies])

    def test_location_facets_are_never_applied(self):
        """Country splits evenly here and job family barely does, but HR mis-tags
        countries, so slicing on them drops postings: never send one."""
        postings = [(i, {"jobFamilyGroup": ["eng" if i < 1990 else "ops"]}) for i in range(2500)]
        location = {i: "ca" if i % 2 else "us" for i in range(2500)}
        jobs, bodies = self._fetch(self._server(postings, location))
        self._assert_all_once(jobs, 2500)
        self.assertFalse([b for b in bodies if "locationCountry" in b["appliedFacets"]])

    def test_facet_that_reaches_every_posting_beats_an_even_one(self):
        """`timeType` splits evenly but 100 postings carry no time type, so they
        would sit in none of its slices; `jobFamilyGroup` reaches them all."""
        postings = [(i, {"jobFamilyGroup": ["eng" if i < 1900 else "ops"],
                         **({"timeType": ["full" if i % 2 else "part"]} if i >= 100 else {})})
                    for i in range(2500)]
        jobs, _ = self._fetch(self._server(postings))
        self._assert_all_once(jobs, 2500)

    def test_posting_in_two_slices_comes_back_once(self):
        """A capped board's page 0 is re-read inside the slices that split it, so
        its postings arrive twice. Each comes back once, with one detail lookup."""
        postings = [(i, {"jobFamilyGroup": ["eng" if i % 2 else "ops"]}) for i in range(2500)]
        route = self._server(postings)

        def blank(url, **kw):  # Accenture's list view: no locationsText
            resp = route(url, **kw)
            for p in resp.json()["jobPostings"]:
                del p["locationsText"]
            return resp

        jobs, fake = self.run_adapter(
            workday, workday.fetch_workday, {"url": self.URL},
            [("POST", "/wday/cxs/acme/Careers/jobs", blank),
             ("GET", "/wday/cxs/acme/Careers/job/",
              jresp(payload={"jobPostingInfo": {"location": "Toronto"}}))])
        self._assert_all_once(jobs, 2500)
        details = [c[1] for c in fake.calls if c[0] == "GET"]
        self.assertEqual(len(details), len(set(details)))

    def test_posting_without_a_path_comes_back_once(self):
        """Some Accenture postings have no `externalPath`; keyed on nothing, they
        came back once per slice that held them (live: one req id six times)."""
        postings = [(i, {"jobFamilyGroup": ["eng" if i % 2 else "ops"]}) for i in range(2500)]
        route = self._server(postings)

        def pathless(url, **kw):
            resp = route(url, **kw)
            for p in resp.json()["jobPostings"]:
                del p["externalPath"]
            return resp

        jobs, _ = self._fetch(pathless)
        self._assert_all_once(jobs, 2500)

    def test_multi_valued_facet_is_never_split_on(self):
        """Skills puts each posting under several values, so its slices overlap:
        on Accenture that tripled the requests (3835) for 79% coverage. A slice
        only Skills could narrow is read to the cap instead."""
        skills = [f"s{k}" for k in range(60)]
        postings = [(i, {"jobFamilyGroup": ["eng" if i < 2400 else "ops"],
                         "Skills": [skills[i % 60], skills[(i + 7) % 60]]})
                    for i in range(2500)]
        jobs, bodies = self._fetch(self._server(postings))
        self.assertFalse([b for b in bodies if "Skills" in b["appliedFacets"]])
        ids = [j["id"] for j in jobs]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(len(ids), self.CAP + 100)  # eng read to the cap, all of ops
        self.assertTrue(all(b["offset"] < self.CAP for b in bodies))

    def test_slice_no_facet_can_narrow_is_read_to_the_cap(self):
        """Every posting is full time, so no split helps: read what the cap
        allows instead of failing the board or re-reading page 0 past it."""
        postings = [(i, {"timeType": ["full"]}) for i in range(2500)]
        jobs, bodies = self._fetch(self._server(postings))
        self.assert_contract(jobs)
        self.assertEqual(len(jobs), self.CAP)
        self.assertEqual(len({j["id"] for j in jobs}), self.CAP)
        self.assertTrue(all(b["offset"] < self.CAP for b in bodies))

    # What a capped board reports, through make_fetcher's fetch_board: its total is
    # only an estimate (the sum of a complete facet's counts), so it says so.

    def _fetch_board(self, route):
        return faults.fetch_offline({"name": "Acme", "type": "workday", "url": self.URL},
                                    [("POST", "/wday/cxs/acme/Careers/jobs", route)])

    def test_capped_slice_reports_the_estimated_board_size(self):
        """Software Engineering holds 2400 postings and only Skills could narrow it, so
        it is read to the cap: 2100 of an estimated 2500 (Accenture: 18,947 of about
        39,393)."""
        skills = [f"s{k}" for k in range(60)]
        postings = [(i, {"jobFamilyGroup": ["eng" if i < 2400 else "ops"],
                         "Skills": [skills[i % 60], skills[(i + 7) % 60]]})
                    for i in range(2500)]
        result = self._fetch_board(self._server(postings))
        self.assertEqual((len(result.jobs), result.error), (2100, None))
        self.assertEqual(result.shortfall, jobwatch.Shortfall(
            read=2100, total=2500, estimate=True, limit=True))
        self.assertEqual(jobwatch.gap_text(result.shortfall),
                         "read 2,100 of about 2,500, stopped at the page limit")

    def test_capped_slice_is_short_when_the_estimate_is_not_above_the_read(self):
        """Only 1000 of 2500 postings carry a time type, so the estimate is 1000; the
        board is still short, of a total it can't know."""
        postings = [(i, {"timeType": ["full"]} if i < 1000 else {}) for i in range(2500)]
        result = self._fetch_board(self._server(postings))
        self.assertEqual((len(result.jobs), result.error), (self.CAP, None))
        self.assertEqual(result.shortfall, jobwatch.Shortfall(
            read=self.CAP, total=None, estimate=True, limit=True))
        self.assertEqual(jobwatch.gap_text(result.shortfall),
                         "read 2,000 of an unknown total, stopped at the page limit")

    def _missing_page(self, route, family, offset):
        """`route`, but the `family` slice's page at `offset` comes back empty."""
        def serve(url, json, **kw):
            resp = route(url, json=json, **kw)
            if json["appliedFacets"] == {"jobFamilyGroup": [family]} and json["offset"] == offset:
                return jresp(payload={**resp.json(), "jobPostings": []})
            return resp
        return serve

    def test_empty_page_inside_a_slice_is_reported(self):
        postings = [(i, {"jobFamilyGroup": ["eng" if i % 2 else "ops"]}) for i in range(2500)]
        result = self._fetch_board(self._missing_page(self._server(postings), "ops", 40))
        self.assertEqual((len(result.jobs), result.error), (2480, None))
        self.assertEqual(result.shortfall,
                         jobwatch.Shortfall(read=2480, total=2500, estimate=True))

    def test_empty_page_inside_a_slice_shows_past_a_low_estimate(self):
        """300 postings carry no job family, so the estimate is 2200, but page 0 of the
        whole board lists 20 of them, which no slice holds: 2200 read with a page of
        the ops slice missing. Its gap of 20 still shows."""
        postings = [(i, {"jobFamilyGroup": ["eng" if i % 2 else "ops"]} if i >= 300 else {})
                    for i in range(2500)]
        result = self._fetch_board(self._missing_page(self._server(postings), "ops", 40))
        self.assertEqual((len(result.jobs), result.error), (2200, None))
        self.assertEqual(result.shortfall,
                         jobwatch.Shortfall(read=2200, total=2220, estimate=True))

    def test_split_board_read_in_full_reports_nothing(self):
        postings = [(i, {"jobFamilyGroup": ["eng" if i % 2 else "ops"]}) for i in range(2500)]
        result = self._fetch_board(self._server(postings))
        self.assertEqual((len(result.jobs), result.error, result.shortfall), (2500, None, None))

    def test_postings_sharing_a_req_id_across_slices_count_apart(self):
        """Every pair of postings shares one req id (two paths each), in two slices.
        Merging the slices keeps all 2500 paths, so the board is read in full."""
        postings = [(i, {"jobFamilyGroup": ["eng" if i % 2 else "ops"]}) for i in range(2500)]
        route = self._server(postings)

        def shared_req(url, **kw):
            resp = route(url, **kw)
            for p in resp.json()["jobPostings"]:
                p["bulletFields"] = [f"R{int(p['title'].split()[1]) // 2}"]
            return resp

        result = self._fetch_board(shared_req)
        self.assertEqual((result.error, result.shortfall), (None, None))


class TestDayforceDescribe(MarkupDescribeCase, unittest.TestCase):
    """The job page has no JobPosting; its __NEXT_DATA__ holds the posting as
    props.pageProps.jobData, the description in three parts under jobPostingContent
    (eSentire, 2026-12-21). An unknown posting answers 404."""

    MODULE = dayforce
    BOARD = {"type": "dayforce", "url": "https://jobs.dayforcehcm.com/en-US/acme/CANDIDATEPORTAL"}
    JOB_URL = "https://jobs.dayforcehcm.com/en-US/acme/CANDIDATEPORTAL/jobs/5959"

    def page(self, job_data):
        data = {"props": {"pageProps": {
                    "jobData": job_data,
                    "dehydratedState": {"queries": [{"state": {"data": {"jobPostingContent": {
                        "jobDescription": "<p>A cached copy.</p>"}}}}]}}},
                "page": "/[clientNamespace]/[careerSiteXRefCode]/jobs/[id]"}
        return (f'<script id="__NEXT_DATA__" type="application/json">{json.dumps(data)}'
                '</script>')

    def test_description_parts(self):
        text, calls = self.describe(self.page({
            "jobPostingId": 5959, "jobTitle": "Data Intern", "jobPostingContent": {
                "jobDescriptionHeader": "<p>About Acme.</p>",
                "jobDescription": "<p>Build things &amp; ship.</p><ul><li>Python</li></ul>",
                "jobDescriptionFooter": None}}))
        self.assertEqual(text, "About Acme.\n\nBuild things & ship.\n\n- Python")
        self.assertEqual(calls, [self.JOB_URL])

    def test_posting_without_content_is_blank(self):
        """Only the posting's own jobData is read, not the page's cached queries."""
        text, _ = self.describe(self.page({"jobPostingId": 5959, "jobPostingContent": ""}))
        self.assertEqual(text, "")

    def test_next_data_that_isnt_json_raises(self):
        with self.assertRaises(ValueError):
            self.describe('<script id="__NEXT_DATA__" type="application/json">{props: 1}'
                          '</script>')

    def test_page_without_next_data_is_blank(self):
        text, _ = self.describe("<html><p>Something else</p></html>")
        self.assertEqual(text, "")


class TestDayforce(AdapterTestCase):
    def _job(self, i):
        return {"jobPostingId": i, "jobTitle": f"Job {i}",
                "postingLocations": [{"cityName": "Halifax", "stateCode": "NS"}],
                "postingStartTimestampUTC": "2026-01-15T00:00:00Z"}

    def test_csrf_handshake_and_paging(self):
        def route(url, **kw):
            start = kw["json"]["paginationStart"]
            if start == 0:
                return jresp(payload={"offset": 0, "count": 25, "maxCount": 40,
                                      "jobPostings": [self._job(i) for i in range(25)]})
            return jresp(payload={"offset": 25, "count": 15, "maxCount": 40,
                                  "jobPostings": [self._job(i) for i in range(25, 40)]})

        rules = [
            ("GET", "/api/auth/csrf", jresp(payload={"csrfToken": "tok123"})),
            ("POST", "/api/geo/sobeys/jobposting/search", route),
            ("GET", "jobs.dayforcehcm.com", jresp(text="<html>landing</html>")),  # prime cookies
        ]
        jobs, fake = self.run_adapter(
            dayforce, dayforce.fetch_dayforce,
            {"url": "https://jobs.dayforcehcm.com/en-CA/sobeys/privateclientsite"}, rules)
        self.assert_contract(jobs)
        self.assertEqual(len(jobs), 40)
        self.assertEqual(jobs[0]["id"], "dayforce:sobeys:0")
        self.assertEqual(jobs[0]["location"], "Halifax, NS")
        # confirm the handshake actually happened: landing GET + csrf GET occurred
        gets = [c[1] for c in fake.calls if c[0] == "GET"]
        self.assertTrue(any("/api/auth/csrf" in u for u in gets))
        self.assertEqual(len([c for c in fake.calls if c[0] == "POST"]), 2)


class TestICIMSCareersHome(AdapterTestCase):
    def _row(self, i):
        return {"data": {"req_id": f"R{i}", "title": f"Job {i}", "full_location": "Toronto, ON",
                         "posted_date": "2026-01-15", "apply_url": f"https://careers.acme.com/jobs/R{i}"}}

    def test_pages_and_stops(self):
        def route(url, **kw):
            # Like the real API: honors `limit`, falls back to 10 rows without it.
            page, limit = kw["params"]["page"], kw["params"].get("limit", 10)
            rows = range((page - 1) * limit, min(page * limit, 150))
            return jresp(payload={"totalCount": 150, "jobs": [self._row(i) for i in rows]})

        jobs, fake = self.run_adapter(
            icims, icims.fetch_icims,
            {"url": "https://careers.acme.com/"},  # non-.icims.com -> careers-home SPA
            [("GET", "careers.acme.com/api/jobs", route)])
        self.assert_contract(jobs)
        self.assertEqual(len(jobs), 150)
        self.assertEqual(jobs[0]["id"], "icims:careers.acme.com:R0")
        gets = [c for c in fake.calls if c[0] == "GET"]
        self.assertEqual(len(gets), 2)
        self.assertEqual(gets[0][2]["params"]["limit"], 100)

    def test_url_uses_vanity_host_not_apply_url(self):
        """apply_url often points to an icims.com backend with a /login suffix;
        the output URL must use the board's vanity host instead."""
        row = {"data": {"req_id": "R1", "title": "Analyst", "full_location": "Toronto",
                        "posted_date": "2026-02-01",
                        "apply_url": "https://exphire-acme.icims.com/jobs/R1/login"}}
        jobs, _ = self.run_adapter(
            icims, icims.fetch_icims,
            {"url": "https://careers.acme.com/"},
            [("GET", "careers.acme.com/api/jobs",
              jresp(payload={"totalCount": 1, "jobs": [row]}))])
        self.assertEqual(jobs[0]["url"], "https://careers.acme.com/jobs/R1")


class TestSuccessFactorsModern(AdapterTestCase):
    """The modern Career Site Builder JSON path, incl. the past-the-end-page
    regression: a later page that drops `jobSearchResult` must end paging and
    keep the jobs already collected — not discard them and fall back to classic."""

    def _item(self, i):
        return {"response": {"id": i, "unifiedStandardTitle": f"Job {i}",
                             "jobLocationShort": "Vancouver, BC",
                             "unifiedStandardStart": "2026-01-01"}}

    def test_paging_past_end_keeps_jobs(self):
        """The board shrank mid-fetch: pages 0-1 declared 25 jobs, then it declares
        15, so page 2 is past the end and answers without jobSearchResult (Teck's
        shape). An empty page's total isn't trusted (it could be 0), so the next pass
        re-reads the board and meets the 15 it now declares."""
        posts = []

        def route(url, **kw):
            page = json.loads(kw["data"])["pageNumber"]  # modern path posts data=, not json=
            posts.append(page)
            total = 25 if len(posts) <= 2 else 15
            rows = range(page * 10, min(page * 10 + 10, 15))
            if not rows:
                return jresp(payload={"totalJobs": total})
            return jresp(payload={"totalJobs": total,
                                  "jobSearchResult": [self._item(i) for i in rows]})

        jobs, _ = self.run_adapter(
            successfactors, successfactors.fetch_successfactors,
            {"name": "Acme", "url": "https://careers.acme.com/search/"},
            [("GET", "careers.acme.com/search", jresp(text="ok")),
             ("POST", "/services/recruiting/v1/jobs", route)])
        self.assert_contract(jobs)
        self.assertEqual(len(jobs), 15)  # NOT 0 (the bug), NOT discarded
        self.assertEqual(jobs[0]["id"], "sf:careers.acme.com:0")
        self.assertEqual(jobs[0]["location"], "Vancouver, BC")
        self.assertEqual(posts, [0, 1, 2, 0, 1])  # the second pass meets the new total

    def _fetch_pages(self, route, reports=None):
        """Fetch a modern board whose jobs API answers every POST through `route`.
        What the adapter reports about its read is appended to `reports`."""
        reports = [] if reports is None else reports
        jobs, _ = self.run_adapter(
            successfactors, successfactors.fetch_successfactors,
            {"name": "Acme", "url": "https://careers.acme.com/search/",
             "report_read": lambda **read: reports.append(read)},
            [("GET", "careers.acme.com/search", jresp(text="ok")),
             ("POST", "/services/recruiting/v1/jobs", route)])
        return jobs

    def _fetch_failing_after_page0(self, failure, reports=None):
        """Page 0 declares 20 jobs and returns 10; every later POST gets `failure()`."""
        def route(url, **kw):
            if json.loads(kw["data"])["pageNumber"] == 0:
                return jresp(payload={"totalJobs": 20,
                                      "jobSearchResult": [self._item(i) for i in range(10)]})
            return failure()
        return self._fetch_pages(route, reports)

    def test_page_missing_results_inside_total_ends_the_pass_and_reports_the_gap(self):
        """No jobSearchResult on a page its own totalJobs says exists ends that pass,
        not the board: after the last pass the 10 jobs read are kept, and reported
        against the 20 declared (#111)."""
        reports = []
        jobs = self._fetch_failing_after_page0(lambda: jresp(payload={"totalJobs": 20}),
                                               reports)
        self.assertEqual(len(jobs), 10)
        self.assertEqual(reports, [{"read": 10, "total": 20, "estimate": False,
                                    "unreadable": 0, "limit": False,
                                    "stopped_at": None, "pages": None, "unplaced": 0}])

    def _replicas(self, total=30, size=10):
        """Live CSB sits behind replicas that order the same jobs differently, and
        consecutive POSTs land on alternating ones. Replica B serves A's page 0 as
        its page 1, so naive paging sees a page of duplicates and misses A's page 1."""
        order_a = list(range(total))
        order_b = order_a[size:2 * size] + order_a[:size] + order_a[2 * size:]
        posts = 0

        def route(url, **kw):
            nonlocal posts
            page = json.loads(kw["data"])["pageNumber"]
            order = (order_a, order_b)[posts % 2]
            posts += 1
            rows = order[page * size:(page + 1) * size]
            if not rows:
                return jresp(payload={"totalJobs": total})
            return jresp(payload={"totalJobs": total,
                                  "jobSearchResult": [self._item(i) for i in rows]})
        return route

    @staticmethod
    def _ids(jobs):
        return sorted(int(j["id"].rsplit(":", 1)[1]) for j in jobs)

    def test_unstable_replica_order_still_returns_every_job(self):
        jobs = self._fetch_pages(self._replicas())
        self.assert_contract(jobs)
        self.assertEqual(self._ids(jobs), list(range(30)))

    def test_board_growing_mid_fetch_pages_its_new_tail(self):
        """Page 1 declares 25 jobs where page 0 declared 20: the next pass must
        reach page 2, which didn't exist when the fetch started."""
        def route(url, **kw):
            page = json.loads(kw["data"])["pageNumber"]
            rows = range(page * 10, min(page * 10 + 10, 25))
            return jresp(payload={"totalJobs": 20 if page == 0 else 25,
                                  "jobSearchResult": [self._item(i) for i in rows]})
        self.assertEqual(self._ids(self._fetch_pages(route)), list(range(25)))

    def test_page0_jobs_without_total_fails_the_board(self):
        """Without totalJobs a full page 0 has no bound to page to, so the board
        can't be known complete."""
        with self.assertRaisesRegex(ValueError, "no total"):
            self._fetch_pages(lambda url, **kw: jresp(
                payload={"jobSearchResult": [self._item(i) for i in range(10)]}))

    def test_empty_page0_with_jobs_declared_fails_the_board(self):
        with self.assertRaisesRegex(RuntimeError, "page 0"):
            self._fetch_pages(lambda url, **kw: jresp(
                payload={"totalJobs": 5, "jobSearchResult": []}))

    def test_jobs_still_missing_after_every_pass_are_reported_once(self):
        """Every page answers, but two of the twelve declared jobs never come back:
        after the last pass the board keeps its 10 jobs and reports the gap, once
        for the whole read rather than once a pass (#111)."""
        posts, reports = [], []

        def route(url, **kw):
            page = json.loads(kw["data"])["pageNumber"]
            posts.append(page)
            rows = range(10) if page == 0 else range(2)
            return jresp(payload={"totalJobs": 12,
                                  "jobSearchResult": [self._item(i) for i in rows]})

        jobs = self._fetch_pages(route, reports)
        self.assertEqual(len(jobs), 10)
        self.assertEqual(reports, [{"read": 10, "total": 12, "estimate": False,
                                    "unreadable": 0, "limit": False,
                                    "stopped_at": None, "pages": None, "unplaced": 0}])
        self.assertEqual(posts, [0, 1] + [0, 1] * (successfactors._MAX_PASSES - 1))

    def test_transport_failure_past_page0_fails_the_board(self):
        """A page that can't be fetched must fail the board, not pass silently as a
        short result (#40); jobwatch then reports it and retries next run."""
        def timeout():
            raise fakehttp.RequestException("Read timed out. (read timeout=20)")
        with self.assertRaises(fakehttp.RequestException):
            self._fetch_failing_after_page0(timeout)

    def test_error_page_past_page0_fails_the_board(self):
        with self.assertRaisesRegex(RuntimeError, "page 1"):
            self._fetch_failing_after_page0(lambda: jresp(status=429, text="slow down"))

    def test_transport_failure_on_page0_falls_back_to_classic(self):
        """Same failure on page 0 can't distinguish "not a modern site" from "the
        network blipped", so it takes the existing fallback rather than raising."""
        def route(url, **kw):
            raise fakehttp.RequestException("Connection reset by peer")

        jobs, fake = self.run_adapter(
            successfactors, successfactors.fetch_successfactors,
            {"name": "Acme", "url": "https://careers.acme.com/search/"},
            [("GET", "careers.acme.com/search", jresp(text="ok")),
             ("POST", "/services/recruiting/v1/jobs", route),
             ("GET", "careers.acme.com/tile-search-results", jresp(text="<html></html>"))])
        self.assertEqual(jobs, [])
        self.assertTrue(any("tile-search-results" in c[1] for c in fake.calls))

    def test_page0_failure_falls_back_to_classic(self):
        # Page-0 non-OK means "not a modern site" -> None -> classic tile scrape.
        # Classic here returns an empty (but valid) tile page, so we get []
        # without an exception — proving the fallback path was taken.
        jobs, fake = self.run_adapter(
            successfactors, successfactors.fetch_successfactors,
            {"name": "Acme", "url": "https://careers.acme.com/search/"},
            [("GET", "careers.acme.com/search", jresp(text="ok")),
             ("POST", "/services/recruiting/v1/jobs", jresp(status=404, text="nope")),
             ("GET", "careers.acme.com/tile-search-results", jresp(text="<html></html>"))])
        self.assertEqual(jobs, [])
        self.assertTrue(any("tile-search-results" in c[1] for c in fake.calls))

    # HCL's shape: location lives only in custom fields the page names in its
    # result-card config, none of which the fixed key list knows.
    CARD_PAGE = """<script>
        jobResultsCardFields.push(
        {
          fieldId: "id",
          label: "Req Id",
          showLabel: false,
          fieldType: "text"
        });
        jobResultsCardFields.push(
        {
          fieldId: "custCountryRegion",
          label: "Country/Region",
          showLabel: false,
          fieldType: "object"
        });
        jobResultsCardFields.push(
        {
          fieldId: "custprimecity",
          label: "Primary City",
          showLabel: false,
          fieldType: "text"
        });
    </script>"""

    def _card_jobs(self, *responses):
        items = [{"response": {"id": str(i), "unifiedStandardTitle": f"Job {i}", **r}}
                 for i, r in enumerate(responses)]

        def route(url, **kw):
            page = json.loads(kw["data"])["pageNumber"]
            return jresp(payload={"totalJobs": len(items),
                                  "jobSearchResult": items if page == 0 else []})

        jobs, _ = self.run_adapter(
            successfactors, successfactors.fetch_successfactors,
            {"name": "Acme", "url": "https://careers.acme.com/go/Jobs/123/"},
            [("GET", "careers.acme.com/go/Jobs", jresp(text=self.CARD_PAGE)),
             ("POST", "/services/recruiting/v1/jobs", route)])
        self.assert_contract(jobs)
        return [j["location"] for j in jobs]

    def test_location_from_declared_card_fields(self):
        self.assertEqual(
            self._card_jobs({"custprimecity": "Montreal", "custCountryRegion": ["Canada"]},
                            {"custCountryRegion": ["Singapore"]}),
            ["Montreal, Canada", "Singapore"])

    # The landing page's appParams carry the filters the board URL selects
    # (HCL's shape: a /go/<category>/<id>/ path plus a Canada facet).
    @staticmethod
    def _app_params(category_id, facet_filters, keywords="", location=""):
        return f"""<script>
            var appParams = {{
                locale:  "en_US",
                categoryId: "{category_id}",
                keywords: "{keywords}",
                location: "{location}",
                pageNumber: "0",
                sortBy: "",
                facetFilters: '{facet_filters}',
                brand: ""
              }};
        </script>"""

    def _posted_bodies(self, landing):
        bodies = []

        def route(url, **kw):
            bodies.append(json.loads(kw["data"]))
            return jresp(payload={"totalJobs": 1, "jobSearchResult":
                                  [self._item(0)] if len(bodies) == 1 else []})

        jobs, _ = self.run_adapter(
            successfactors, successfactors.fetch_successfactors,
            {"name": "Acme", "url": "https://careers.acme.com/go/Jobs/9558355/"},
            [("GET", "careers.acme.com/go/Jobs", jresp(text=landing)),
             ("POST", "/services/recruiting/v1/jobs", route)])
        self.assertEqual(len(jobs), 1)  # took the modern path, no classic fallback
        return bodies

    def test_page_filters_reach_post_body(self):
        landing = self._app_params(
            "9558355", r"\x7B\x22custCountryRegion\x22\x3A\x5B\x22Canada\x22\x5D\x7D")
        body = self._posted_bodies(landing)[0]
        self.assertEqual(body["categoryId"], 9558355)  # an int: a string gets HTML back
        self.assertEqual(body["facetFilters"], {"custCountryRegion": ["Canada"]})

    def test_filtered_page0_failure_falls_back_to_classic(self):
        landing = self._app_params("9558355", "")
        jobs, fake = self.run_adapter(
            successfactors, successfactors.fetch_successfactors,
            {"name": "Acme", "url": "https://careers.acme.com/go/Jobs/9558355/"},
            [("GET", "careers.acme.com/go/Jobs/9558355/tile-search-results",
              jresp(text="<html></html>")),
             ("GET", "careers.acme.com/go/Jobs", jresp(text=landing)),
             ("POST", "/services/recruiting/v1/jobs", jresp(text="<!DOCTYPE html>"))])
        self.assertEqual(jobs, [])
        posts = [c for c in fake.calls if c[0] == "POST"]
        self.assertEqual(json.loads(posts[0][2]["data"])["categoryId"], 9558355)
        self.assertTrue(any("tile-search-results" in c[1] for c in fake.calls))

    def test_page_without_filters_posts_unfiltered_body(self):
        body = self._posted_bodies(self._app_params("", ""))[0]
        self.assertEqual(body, {"keywords": "", "locale": "en_US", "location": "",
                                "pageNumber": 0, "sortBy": "date"})

    def test_page_keywords_and_location_reach_post_body(self):
        body = self._posted_bodies(
            self._app_params("", "", keywords=r"co\x2Dop", location="Québec"))[0]
        self.assertEqual((body["keywords"], body["location"]), ("co-op", "Québec"))
        self.assertNotIn("categoryId", body)

    def test_known_location_key_beats_card_fields(self):
        self.assertEqual(
            self._card_jobs({"jobLocationShort": "Toronto, ON",
                             "custprimecity": "Others", "custCountryRegion": ["Canada"]}),
            ["Toronto, ON"])


class TestSuccessFactorsModernShortfall(unittest.TestCase):
    """What the modern path reports about how much of a board it read, through
    make_fetcher's fetch_board (#111): a board still short after its last pass keeps
    its jobs and reports the gap, instead of failing."""

    BOARD = {"name": "Acme", "type": "successfactors", "url": "https://careers.acme.com/search/"}
    _item = TestSuccessFactorsModern._item

    def _fetch(self, route):
        """`route(page)` answers the jobs API for each 0-based pageNumber: (rows, total)
        or an HTTP status."""
        posts = []

        def page(url, data=None, **kw):
            number = json.loads(data)["pageNumber"]
            posts.append(number)
            got = route(number)
            if isinstance(got, int):
                return jresp(status=got)
            rows, total = got
            payload = {"totalJobs": total}
            if rows or not number:  # a later empty page leaves it out, as SF does
                payload["jobSearchResult"] = rows
            return jresp(payload=payload)
        result = faults.fetch_offline(self.BOARD, [
            ("GET", "careers.acme.com/search", jresp(text="ok")),
            ("POST", "/services/recruiting/v1/jobs", page)])
        return result, posts

    def items(self, start, stop):
        return [self._item(n) for n in range(start, stop)]

    def test_empty_later_pages_end_each_pass_and_the_gap_is_reported(self):
        """Page 1 never answers with jobs: every pass ends there, and after the last
        one the 10 jobs read are kept against the 25 declared."""
        result, posts = self._fetch(lambda p: (self.items(0, 10), 25) if p == 0 else ([], 25))
        self.assertIsNone(result.error)
        self.assertEqual(len(result.jobs), 10)
        self.assertEqual(result.shortfall, jobwatch.Shortfall(read=10, total=25))
        self.assertEqual(posts, [0, 1] + [0, 1] * (successfactors._MAX_PASSES - 1))

    def test_an_empty_page_declaring_no_jobs_keeps_the_total_before_it(self):
        result, _ = self._fetch(lambda p: (self.items(0, 10), 25) if p == 0 else ([], 0))
        self.assertEqual((len(result.jobs), result.error), (10, None))
        self.assertEqual(result.shortfall, jobwatch.Shortfall(read=10, total=25))

    def test_a_later_page_that_is_not_a_job_list_fails(self):
        def page(url, data=None, **kw):
            if json.loads(data)["pageNumber"] == 0:
                return jresp(payload={"totalJobs": 15, "jobSearchResult": self.items(0, 10)})
            return jresp(payload={"error": "session expired"})
        result = faults.fetch_offline(self.BOARD, [
            ("GET", "careers.acme.com/search", jresp(text="ok")),
            ("POST", "/services/recruiting/v1/jobs", page)])
        self.assertEqual(result.jobs, [])
        self.assertIn("page 1 failed", result.error)

    def test_full_read_reports_nothing(self):
        result, posts = self._fetch(lambda p: (self.items(10 * p, min(10 * p + 10, 15)), 15))
        self.assertEqual((len(result.jobs), result.error, result.shortfall), (15, None, None))
        self.assertEqual(posts, [0, 1])

    def test_a_board_completed_by_a_later_pass_reports_nothing(self):
        """The first pass gets page 1 empty, the second gets it whole."""
        answers = iter([(self.items(0, 10), 15), ([], 15),
                        (self.items(0, 10), 15), (self.items(10, 15), 15)])
        result, posts = self._fetch(lambda p: next(answers))
        self.assertEqual((len(result.jobs), result.error, result.shortfall), (15, None, None))
        self.assertEqual(posts, [0, 1, 0, 1])

    def test_unreadable_rows_count_as_received_and_are_reported_apart(self):
        """Of 11 rows received, 2 can't be read (an empty one and one that isn't a
        posting object): a gap of 2 against 13, or none against 11, and the 2
        unreadable rows are reported either way."""
        first = self.items(0, 8) + [None, "not a posting"]
        for total in (13, 11):
            with self.subTest(total=total):
                result, _ = self._fetch(
                    lambda p: (first, total) if p == 0 else (self.items(10, 11), total)
                    if p == 1 else ([], total))
                self.assertIsNone(result.error)
                self.assertEqual(len(result.jobs), 9)
                self.assertEqual(result.shortfall,
                                 jobwatch.Shortfall(read=11, total=total, unreadable=2))

    def test_a_row_whose_posting_is_not_an_object_is_unreadable(self):
        rows = self.items(0, 2) + [{"response": "not a posting"}]
        result, _ = self._fetch(lambda p: (rows, 3) if p == 0 else ([], 3))
        self.assertEqual((len(result.jobs), result.error), (2, None))
        self.assertEqual(result.shortfall, jobwatch.Shortfall(read=3, total=3, unreadable=1))

    def test_declared_postings_but_none_returned_fails(self):
        result, _ = self._fetch(lambda p: ([], 12))
        self.assertEqual(result.jobs, [])
        self.assertIn("page 0 has no jobs", result.error)

    def test_a_page_request_that_errors_fails(self):
        result, _ = self._fetch(lambda p: (self.items(0, 10), 15) if p == 0 else 500)
        self.assertEqual(result.jobs, [])
        self.assertIn("page 1 failed", result.error)


class TestPhenom(AdapterTestCase):
    """HTML-config scraper: reads the `var phApp` object off the landing page for
    the widget endpoint, then pages the /widgets JSON API."""

    LANDING = ('<html><head><script>var phApp = {"widgetApiEndpoint": '
               '"https://careers.acme.com/api/widgets", "locale": "en_CA", '
               '"country": "canada", "pageId": "page1"};</script></head></html>')

    def _job(self, i):
        return {"jobId": f"J{i}", "title": "Software &amp; Data Intern",
                "cityStateCountry": "Toronto, ON, Canada",
                "postedDate": "2026-01-15", "applyUrl": f"https://careers.acme.com/job/J{i}"}

    def test_reads_config_and_pages(self):
        def widgets(url, **kw):
            frm = kw["json"]["from"]
            if frm == 0:
                jobs = [self._job(i) for i in range(100)]
                return jresp(payload={"refineSearch": {"totalHits": 130, "data": {"jobs": jobs}}})
            jobs = [self._job(i) for i in range(100, 130)]
            return jresp(payload={"refineSearch": {"totalHits": 130, "data": {"jobs": jobs}}})

        jobs, fake = self.run_adapter(
            phenom, phenom.fetch_phenom,
            {"url": "https://careers.acme.com/careers"},
            [("GET", "careers.acme.com/careers", jresp(text=self.LANDING)),
             ("POST", "careers.acme.com/api/widgets", widgets)])
        self.assert_contract(jobs)
        self.assertEqual(len(jobs), 130)
        self.assertEqual(jobs[0]["id"], "phenom:careers.acme.com:J0")
        self.assertEqual(jobs[0]["title"], "Software & Data Intern")  # html-unescaped
        self.assertEqual(len([c for c in fake.calls if c[0] == "POST"]), 2)

    def test_subsite_prefix_widgets_endpoint(self):
        """A URL with a sub-site prefix (e.g. /campus/) should hit the
        prefixed widgets endpoint, not the root one from phApp config."""
        landing = ('<html><head><script>var phApp = {"widgetApiEndpoint": '
                   '"https://careers.acme.com/widgets", "baseUrl": '
                   '"https://careers.acme.com/ca/en/", "locale": "en_ca", '
                   '"country": "ca", "pageId": "page25"};</script></head></html>')
        data = {"refineSearch": {"totalHits": 1, "data": {"jobs": [self._job(0)]}}}
        jobs, fake = self.run_adapter(
            phenom, phenom.fetch_phenom,
            {"url": "https://careers.acme.com/campus/ca/en/search-results"},
            [("GET", "careers.acme.com/campus/ca/en/search-results", jresp(text=landing)),
             ("POST", "careers.acme.com/campus/widgets", jresp(payload=data))])
        self.assert_contract(jobs)
        self.assertEqual(len(jobs), 1)
        posts = [c for c in fake.calls if c[0] == "POST"]
        self.assertIn("/campus/widgets", posts[0][1])

    def test_multi_location_lists_every_city(self):
        """A posting open in several cities lists all of them, not just the
        primary one in cityStateCountry — otherwise location filters miss it."""
        job = {**self._job(0), "cityStateCountry": "Montreal, Quebec",
               "multi_location": ["Ottawa, Ontario", "Toronto, Ontario", "Montreal, Quebec"]}
        data = {"refineSearch": {"totalHits": 1, "data": {"jobs": [job]}}}
        jobs, _ = self.run_adapter(
            phenom, phenom.fetch_phenom,
            {"url": "https://careers.acme.com/careers"},
            [("GET", "careers.acme.com/careers", jresp(text=self.LANDING)),
             ("POST", "careers.acme.com/api/widgets", jresp(payload=data))])
        self.assert_contract(jobs)
        self.assertEqual(jobs[0]["location"],
                         "Ottawa, Ontario; Toronto, Ontario; Montreal, Quebec")

    def test_workday_backend_uses_workday_id(self):
        """When applyUrl points to Workday, the ID should use the Workday
        tenant:reqId format so seen.json dedup works across adapters."""
        wd_job = {"jobId": "R-12345", "title": "Intern",
                  "cityStateCountry": "Toronto",
                  "postedDate": "2026-01-15",
                  "applyUrl": "https://acme.wd5.myworkdayjobs.com/site/job/Loc/Title_R-12345/apply"}
        data = {"refineSearch": {"totalHits": 1, "data": {"jobs": [wd_job]}}}
        jobs, _ = self.run_adapter(
            phenom, phenom.fetch_phenom,
            {"url": "https://careers.acme.com/careers"},
            [("GET", "careers.acme.com/careers", jresp(text=self.LANDING)),
             ("POST", "careers.acme.com/api/widgets", jresp(payload=data))])
        self.assert_contract(jobs)
        self.assertEqual(jobs[0]["id"], "acme:R-12345")

    def test_workday_apply_suffix_stripped(self):
        """Workday-backed applyUrls ending in /apply should have the suffix removed."""
        wd_job = {"jobId": "R-99", "title": "Intern",
                  "cityStateCountry": "Toronto",
                  "postedDate": "2026-01-15",
                  "applyUrl": "https://acme.wd5.myworkdayjobs.com/site/job/Loc/Title_R-99/apply"}
        data = {"refineSearch": {"totalHits": 1, "data": {"jobs": [wd_job]}}}
        jobs, _ = self.run_adapter(
            phenom, phenom.fetch_phenom,
            {"url": "https://careers.acme.com/careers"},
            [("GET", "careers.acme.com/careers", jresp(text=self.LANDING)),
             ("POST", "careers.acme.com/api/widgets", jresp(payload=data))])
        self.assertFalse(jobs[0]["url"].endswith("/apply"))
        self.assertEqual(jobs[0]["url"],
                         "https://acme.wd5.myworkdayjobs.com/site/job/Loc/Title_R-99")

    BASE_LANDING = ('<html><head><script>var phApp = {"widgetApiEndpoint": '
                    '"https://careers.acme.com/widgets", "baseUrl": '
                    '"https://careers.acme.com/global/en/", "locale": "en_global", '
                    '"country": "global", "pageId": "page1"};</script></head></html>')

    def _unlinked(self, board_url, landing, widgets):
        """The job fetch_phenom builds from a posting with no applyUrl (BRP's
        `externalApply: false`), on the board at `board_url`."""
        posting = {k: v for k, v in self._job(0).items() if k != "applyUrl"}
        data = {"refineSearch": {"totalHits": 1, "data": {"jobs": [posting]}}}
        [job], _ = self.run_adapter(
            phenom, phenom.fetch_phenom, {"url": board_url},
            [("GET", board_url, jresp(text=landing)),
             ("POST", widgets, jresp(payload=data))])
        return job

    def test_posting_without_apply_url_links_its_job_page(self):
        """The site's baseUrl plus job/<jobId> is the posting's own page; the id
        doesn't move, so seen.json still knows the job."""
        job = self._unlinked("https://careers.acme.com", self.BASE_LANDING,
                             "careers.acme.com/widgets")
        self.assertEqual(job["url"], "https://careers.acme.com/global/en/job/J0")
        self.assertEqual(job["id"], "phenom:careers.acme.com:J0")

    def test_job_page_keeps_the_sub_site_prefix(self):
        """PwC's campus postings live under /campus/ (the baseUrl alone is 410)."""
        landing = self.BASE_LANDING.replace("/global/en/", "/ca/en/")
        job = self._unlinked("https://careers.acme.com/campus/ca/en/search-results",
                             landing, "careers.acme.com/campus/widgets")
        self.assertEqual(job["url"], "https://careers.acme.com/campus/ca/en/job/J0")

    def test_posting_without_apply_url_or_base_url_keeps_the_board_url(self):
        job = self._unlinked("https://careers.acme.com/careers", self.LANDING,
                             "careers.acme.com/api/widgets")
        self.assertEqual(job["url"], "https://careers.acme.com/careers")

    def test_posting_without_job_id_keeps_the_board_url(self):
        """jobSeqNo still keys the job, but it is not the page's path."""
        posting = {"jobSeqNo": "ACMEJ0", "title": "Intern", "cityStateCountry": "Toronto"}
        data = {"refineSearch": {"totalHits": 1, "data": {"jobs": [posting]}}}
        [job], _ = self.run_adapter(
            phenom, phenom.fetch_phenom, {"url": "https://careers.acme.com"},
            [("GET", "https://careers.acme.com", jresp(text=self.BASE_LANDING)),
             ("POST", "careers.acme.com/widgets", jresp(payload=data))])
        self.assertEqual((job["id"], job["url"]),
                         ("phenom:careers.acme.com:ACMEJ0", "https://careers.acme.com"))

    def test_native_phenom_keeps_phenom_id(self):
        """Non-Workday applyUrls keep the phenom: prefix."""
        data = {"refineSearch": {"totalHits": 1, "data": {"jobs": [self._job(0)]}}}
        jobs, _ = self.run_adapter(
            phenom, phenom.fetch_phenom,
            {"url": "https://careers.acme.com/careers"},
            [("GET", "careers.acme.com/careers", jresp(text=self.LANDING)),
             ("POST", "careers.acme.com/api/widgets", jresp(payload=data))])
        self.assertEqual(jobs[0]["id"], "phenom:careers.acme.com:J0")


class TestPhenomDescribe(AdapterTestCase):
    """The inbox's description hook follows the job's link. Most Phenom postings link
    to Workday (1398 of 1398 Workday links in 2026-12-20's config were
    `<host>/<site>/job/...`, under the tenant id prefix): those go through Workday's own
    hook, as the Workday page's JobPosting text is flattened. A Phenom job page (a
    posting without an applyUrl links there) is read for its `phApp.ddo` job; any other
    page for its JobPosting (Snowflake's Ashby pages). A posting on a site with no
    baseUrl carries the board's URL, the search page."""

    BOARD = {"type": "phenom", "url": "https://careers.acme.com/careers"}
    WORKDAY_URL = "https://acme.wd3.myworkdayjobs.com/External/job/Toronto/Data-Intern_R1"

    def job(self, apply_url):
        """A job as fetch_phenom builds it from a posting with `apply_url`."""
        posting = {"jobId": "R1", "title": "Data Intern", "cityStateCountry": "Toronto",
                   "applyUrl": apply_url}
        data = {"refineSearch": {"totalHits": 1, "data": {"jobs": [posting]}}}
        [job], _ = self.run_adapter(phenom, phenom.fetch_phenom, self.BOARD, [
            ("GET", "careers.acme.com/careers", jresp(text=TestPhenom.LANDING)),
            ("POST", "careers.acme.com/api/widgets", jresp(payload=data))])
        return job

    def describe(self, job, rules):
        """Pages are read through common's HTTP, Workday's API through workday's."""
        with fakehttp.offline(common, rules) as pages, fakehttp.offline(workday, rules) as api:
            return phenom.describe(job, self.BOARD), pages.calls + api.calls

    def test_workday_link_uses_the_workday_detail_endpoint(self):
        detail = {"jobPostingInfo": {"jobDescription": "<p>Build things.</p><ul><li>SQL</li></ul>"}}
        text, calls = self.describe(self.job(self.WORKDAY_URL + "/apply"), [
            ("GET", "https://acme.wd3.myworkdayjobs.com/wday/cxs/acme/External"
                    "/job/Toronto/Data-Intern_R1", jresp(payload=detail))])
        self.assertEqual(text, "Build things.\n\n- SQL")
        self.assertEqual([c[1] for c in calls],  # the link's "/apply" is not the job's path
                         ["https://acme.wd3.myworkdayjobs.com/wday/cxs/acme/External"
                          "/job/Toronto/Data-Intern_R1"])

    def test_other_link_reads_the_job_page(self):
        url = "https://jobs.ashbyhq.com/acme/3136a5a5"
        text, calls = self.describe(self.job(url), [
            ("GET", url, jresp(text=job_posting_page("<p>Build things.</p>")))])
        self.assertEqual(text, "Build things.")
        self.assertEqual([c[1] for c in calls], [url])

    @staticmethod
    def phenom_page(posting_text, description):
        """A Phenom job page: its JobPosting's description is `posting_text` as the
        site writes it (None: an empty JobPosting block), and `phApp.ddo` holds the job
        with `description` (HTML)."""
        ddo = {"jobDetail": {"status": 200, "data": {"job": {
            "jobId": "J0", "description": description}}}}
        ld = ("" if posting_text is None else json.dumps(
            {"@context": "https://schema.org", "@type": "JobPosting",
             "title": "Data Intern", "description": posting_text}))
        return (f'<html><script type="application/ld+json">{ld}</script>'
                f'<script>phApp.ddo = {json.dumps(ddo)}; phApp.x = {{}};</script></html>')

    def unlinked_job(self):
        """A job fetch_phenom links to its page on the site (no applyUrl, a baseUrl)."""
        posting = {"jobId": "J0", "title": "Data Intern", "cityStateCountry": "Toronto"}
        data = {"refineSearch": {"totalHits": 1, "data": {"jobs": [posting]}}}
        [job], _ = self.run_adapter(phenom, phenom.fetch_phenom, self.BOARD, [
            ("GET", "careers.acme.com/careers", jresp(text=TestPhenom.BASE_LANDING)),
            ("POST", "careers.acme.com/widgets", jresp(payload=data))])
        return job

    def test_own_job_page_is_plain_text_from_its_ddo(self):
        """BRP, OpenText and Lilly write the JobPosting's description HTML-escaped, so
        that reads as literal tags; the page's phApp.ddo job holds the HTML itself.
        A brace inside the description doesn't end the job early."""
        html = '<p class="MsoNormal">Build {things.</p><ul><li>SQL</li></ul>'
        url = "https://careers.acme.com/global/en/job/J0"
        text, calls = self.describe(self.unlinked_job(), [
            ("GET", url, jresp(text=self.phenom_page(escape(html), html)))])
        self.assertEqual(text, "Build {things.\n\n- SQL")
        self.assertEqual([c[1] for c in calls], [url])

    def test_own_job_page_without_a_job_posting_reads_its_ddo(self):
        """Bell and PwC campus pages carry an empty JobPosting block."""
        text, _ = self.describe(self.unlinked_job(), [
            ("GET", "/global/en/job/J0",
             jresp(text=self.phenom_page(None, "<p>Build things.</p>")))])
        self.assertEqual(text, "Build things.")

    def test_posting_without_a_link_is_blank_without_a_request(self):
        """No applyUrl and no baseUrl: the job has the board's URL, the search page."""
        text, calls = self.describe(self.job(""), [])
        self.assertEqual((text, calls), ("", []))

    def test_failing_response_raises(self):
        """The inbox step treats a raised error as "not fetched"."""
        for link, requested in [
                (self.WORKDAY_URL, "/wday/cxs/acme/External/job/Toronto/Data-Intern_R1"),
                ("https://jobs.ashbyhq.com/acme/3136a5a5", "https://jobs.ashbyhq.com/acme/3136a5a5")]:
            with self.subTest(link=link), self.assertRaises(RuntimeError):
                self.describe(self.job(link), [("GET", requested, jresp(status=500))])


class TestEightfold(AdapterTestCase):
    """PCSX site: pulls _csrf token + API domain from the landing HTML, then pages
    /api/pcsx/search (10 per page)."""

    LANDING = ('<html><head><meta name="_csrf" content="csrf-tok">'
               '<script>{"domain":"acme.com"}</script></head></html>')

    def _pos(self, i):
        return {"id": i, "name": f"Job {i}", "locations": ["Toronto, ON", "Remote"],
                "postedTs": 1704067200, "positionUrl": f"/careers/job/{i}"}

    def test_reads_csrf_domain_and_pages(self):
        def search(url, **kw):
            start = kw["params"]["start"]
            if start == 0:
                return jresp(payload={"data": {"count": 15,
                                               "positions": [self._pos(i) for i in range(10)]}})
            return jresp(payload={"data": {"count": 15,
                                           "positions": [self._pos(i) for i in range(10, 15)]}})

        jobs, fake = self.run_adapter(
            eightfold, eightfold.fetch_eightfold,
            {"url": "https://careers.acme.com/careers"},
            [("GET", "careers.acme.com/api/pcsx/search", search),
             ("GET", "careers.acme.com/careers", jresp(text=self.LANDING))])
        self.assert_contract(jobs)
        self.assertEqual(len(jobs), 15)
        self.assertEqual(jobs[0]["id"], "ef:acme.com:0")
        self.assertEqual(jobs[0]["location"], "Toronto, ON; Remote")
        self.assertEqual(jobs[0]["posted"], "2024-01-01")

    def test_missing_csrf_raises(self):
        with self.assertRaises(RuntimeError):
            self.run_adapter(
                eightfold, eightfold.fetch_eightfold,
                {"url": "https://careers.acme.com/careers"},
                [("GET", "careers.acme.com/careers", jresp(text="<html>no token</html>"))])


class TestEightfoldDescribe(AdapterTestCase):
    """The inbox's description hook reads /api/pcsx/position_details, which needs no
    CSRF token: its `jobDescription` is HTML, where the job page's JobPosting text comes
    flattened and cut short (Microsoft: 3452 characters of text against 10761, 2026-12-20)."""

    BOARD = {"url": "https://careers.acme.com/careers"}

    def job(self):
        """A job as fetch_eightfold builds it, for a site declaring domain acme.com."""
        position = {"id": 446718947455, "name": "Data Intern", "locations": ["Toronto"],
                    "positionUrl": "/careers/job/446718947455"}
        [job], _ = self.run_adapter(eightfold, eightfold.fetch_eightfold, self.BOARD, [
            ("GET", "careers.acme.com/api/pcsx/search",
             jresp(payload={"data": {"count": 1, "positions": [position]}})),
            ("GET", "careers.acme.com/careers", jresp(text=TestEightfold.LANDING))])
        return job

    def describe(self, job, rules):
        with fakehttp.offline(eightfold, rules) as fake:
            return eightfold.describe(job, self.BOARD), fake

    def test_description_from_position_details(self):
        details = {"status": 200, "data": {
            "id": 446718947455, "name": "Data Intern",
            "jobDescription": "<h2><b>About</b></h2><p>Build things &amp; ship.</p>"
                              "<ul><li>Python</li></ul>"}}
        text, fake = self.describe(self.job(), [
            ("GET", "https://careers.acme.com/api/pcsx/position_details",
             jresp(payload=details))])
        self.assertEqual(text, "About\n\nBuild things & ship.\n\n- Python")
        [(_, _, kw)] = fake.calls
        self.assertEqual(kw["params"], {"position_id": "446718947455", "domain": "acme.com"})

    def test_no_description_is_blank(self):
        for payload in [{"status": 200, "data": {"id": 1}}, {"status": 200, "data": None}, {}]:
            with self.subTest(payload=payload):
                text, _ = self.describe(self.job(), [
                    ("GET", "/api/pcsx/position_details", jresp(payload=payload))])
                self.assertEqual(text, "")

    def test_failing_response_raises(self):
        """The inbox step treats a raised error as "not fetched"."""
        with self.assertRaises(RuntimeError):  # FakeResponse.raise_for_status
            self.describe(self.job(), [("GET", "/api/pcsx/position_details", jresp(status=404))])


class TestRadancy(AdapterTestCase):
    """Server-rendered HTML search page, paged with ?p=N. Covers all three
    templates: (A) data-title attr + location span inside the <a>; (B) title is the
    link text, location is a sibling span after the </a>; (C) a job-title heading +
    a result-location span inside the <a> (differently-named location class)."""

    PAGE1 = (
        '<a data-job-id="J1" data-title="Software Intern &amp; Co-op" href="/job/J1">'
        '<span class="job-location">Toronto, ON</span></a>'
        '<a data-job-id="J2" href="/job/J2">Data Analyst</a>'
        '<span class="job-location">Montreal, QC</span>'
        '<a data-job-id="J3" href="/job/J3">'
        '<h2 class="section29__search-results-job-title">Named Account Manager</h2>'
        '<span class="section29__result-location">Calgary, AB</span>'
        '<span class="section29__result-category"><span>Sales</span></span></a>'
        '<a data-job-id="J4" href="/job/J4">Associate Analyst</a>'
        '<div class="bottom-info-wrapper"><ul><li class="search-results-list__job-info '
        'job-location">Toronto, Ontario</li></ul></div>')

    def test_parses_both_templates_and_stops(self):
        def route(url, **kw):
            return jresp(text=self.PAGE1 if "p=1" in url else "<html>no jobs</html>")

        jobs, fake = self.run_adapter(
            radancy, radancy.fetch_radancy,
            {"url": "https://careers.acme.com/search-jobs?orgIds=123"},
            [("GET", "careers.acme.com/search-jobs", route)])
        self.assert_contract(jobs)
        self.assertEqual(len(jobs), 4)
        self.assertEqual(jobs[0]["id"], "radancy:careers.acme.com:J1")
        self.assertEqual(jobs[0]["title"], "Software Intern & Co-op")  # data-title, unescaped
        self.assertEqual(jobs[0]["location"], "Toronto, ON")
        self.assertEqual(jobs[1]["title"], "Data Analyst")            # link-text template
        self.assertEqual(jobs[1]["location"], "Montreal, QC")         # sibling span
        # Template C: heading title + result-location span — no bleed of the
        # location/category text into the title, location parsed from result-location.
        self.assertEqual(jobs[2]["title"], "Named Account Manager")
        self.assertEqual(jobs[2]["location"], "Calgary, AB")
        # Template D: link-text title + location in a sibling <li> (not <span>),
        # sitting >300 chars after </a> — closes on any tag, bounded by next anchor.
        self.assertEqual(jobs[3]["title"], "Associate Analyst")
        self.assertEqual(jobs[3]["location"], "Toronto, Ontario")
        self.assertGreaterEqual(len([c for c in fake.calls if c[0] == "GET"]), 2)

    # Trimmed from careers.munichre.com (2026-12): the location <li> opens with an
    # empty icon <i class="icon"></i>, and the text sits in a <span> after it.
    MUNICHRE = (
        '<h5 class="search-results-list__job-title">'
        '<a class="search-results-list__job-link" href="/en/job/princeton/director-cyber-claims/3342/47768273728"'
        ' data-job-id="47768273728" id="job-47768273728">Director Cyber Claims</a></h5>'
        '<ul class="search-results-list__job-info-list">'
        '<li class="search-results-list__job-info job-list-01-list__job-info--location">'
        '<i class="icon"></i> <span>Princeton, United States; Atlanta, United States</span> </li>'
        '<li class="search-results-list__job-info job-list-01-list__job-info--category">'
        '<i class="icon"></i> <span>Claims &amp; Underwriting</span> </li></ul>'
        '<button type="button" class="js-save-job-btn" data-job-id="47768273728">'
        '<i class="icon"></i><span class="sr-only">Save for Later</span></button>')

    def test_location_after_empty_icon(self):
        def route(url, **kw):
            return jresp(text=self.MUNICHRE if "p=1" in url else "<html>no jobs</html>")

        jobs, _ = self.run_adapter(
            radancy, radancy.fetch_radancy,
            {"url": "https://careers.munichre.com/en/search-jobs"},
            [("GET", "careers.munichre.com/en/search-jobs", route)])
        self.assert_contract(jobs)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["title"], "Director Cyber Claims")
        self.assertEqual(jobs[0]["location"],
                         "Princeton, United States; Atlanta, United States")

    @staticmethod
    def _paged(declared=None):
        """Route serving one fresh job per page, forever. `declared` puts the
        live template's page count on <section id="search-results">."""
        def route(url, **kw):
            p = parse_qs(urlparse(url).query)["p"][0]  # not "p=1" in url: p=10 matches
            section = ('<section id="search-results" data-total-results="675" '
                       f'data-total-pages="{declared}" data-current-page="{p}" '
                       'data-records-per-page="15">' if declared is not None else "<section>")
            return jresp(text=f'{section}<a data-job-id="J{p}" href="/job/J{p}">Job {p}</a>'
                              '<span class="job-location">Remote</span></section>')
        return route

    def _get_pages(self, fake):
        return [int(parse_qs(urlparse(c[1]).query)["p"][0])
                for c in fake.calls if c[0] == "GET"]

    def test_pages_through_every_declared_page(self):
        # 45 declared pages, past the 41-page limit used when no count is declared.
        jobs, fake = self.run_adapter(
            radancy, radancy.fetch_radancy,
            {"url": "https://careers.acme.com/search-jobs"},
            [("GET", "careers.acme.com/search-jobs", self._paged(declared=45))])
        self.assert_contract(jobs)
        self.assertEqual(len(jobs), 45)
        self.assertEqual(self._get_pages(fake), list(range(1, 46)))  # never p=46

    def test_declared_count_still_stops_on_a_page_with_no_new_jobs(self):
        # The count says 45, but from page 10 on the server repeats page 9's job.
        paged = self._paged(declared=45)

        def route(url, **kw):
            p = int(parse_qs(urlparse(url).query)["p"][0])
            return paged(url.replace(f"p={p}", "p=9") if p > 9 else url)

        jobs, fake = self.run_adapter(
            radancy, radancy.fetch_radancy,
            {"url": "https://careers.acme.com/search-jobs"},
            [("GET", "careers.acme.com/search-jobs", route)])
        self.assertEqual(len(jobs), 9)
        self.assertEqual(self._get_pages(fake), list(range(1, 11)))

    def test_no_declared_count_stops_at_the_limit(self):
        jobs, fake = self.run_adapter(
            radancy, radancy.fetch_radancy,
            {"url": "https://careers.acme.com/search-jobs", "name": "Acme"},
            [("GET", "careers.acme.com/search-jobs", self._paged())])
        self.assertEqual(len(jobs), 41)  # jobs fetched so far still come back
        self.assertEqual(self._get_pages(fake), list(range(1, 42)))


class TestRadancyShortfall(unittest.TestCase):
    """What a Radancy board reports about how much of it was read, through make_fetcher's
    fetch_board (#112, #142). Page 1 declares a job total and a page count, or, on some
    templates, nothing, and then paging stops at FALLBACK_PAGES. The read stops at a
    page with no new jobs."""

    BOARD = {"name": "Acme", "type": "radancy", "url": "https://careers.acme.com/search-jobs"}

    @staticmethod
    def anchor(jid, href=None):
        return (f'<a data-job-id="{jid}" href="{href or f"/job/{jid}"}">Job {jid}</a>'
                '<span class="job-location">Remote</span>')

    def _fetch(self, pages, declared=None, job_total=None, results_total=None):
        """`pages` maps a page number to its anchors (a list of job ids or HTML), or to
        an HTTP status. A page not listed has no jobs. `declared` is the page count;
        `job_total` and `results_total` are the job total and the total with content
        pages (data-total-job-results, data-total-results), each left out when None."""
        def route(url, **kw):
            got = pages.get(int(parse_qs(urlparse(url).query)["p"][0]), [])
            if isinstance(got, int):
                return jresp(status=got)
            attrs = "".join(f' data-{name}="{value}"' for name, value in (
                ("total-results", results_total), ("total-job-results", job_total),
                ("total-pages", declared)) if value is not None)
            section = f'<section id="search-results"{attrs}>' if attrs else "<section>"
            rows = "".join(a if a.startswith("<") else self.anchor(a) for a in got)
            return jresp(text=f"{section}{rows}</section>")
        return faults.fetch_offline(self.BOARD, [("GET", "careers.acme.com/search-jobs", route)])

    def test_full_read_reports_nothing(self):
        for declared in (3, None):
            with self.subTest(declared=declared):
                result = self._fetch({1: ["J1", "J2"], 2: ["J3"], 3: ["J4"]}, declared)
                self.assertEqual((len(result.jobs), result.error, result.shortfall),
                                 (4, None, None))

    def test_an_empty_page_before_the_last_declared_one_is_reported(self):
        result = self._fetch({1: ["J1", "J2"]}, declared=3)
        self.assertEqual((len(result.jobs), result.error), (2, None))
        self.assertEqual(result.shortfall, jobwatch.Shortfall(read=2, stopped_at=2, pages=3))

    def test_a_page_of_repeats_before_the_last_declared_one_is_reported(self):
        result = self._fetch({1: ["J1", "J2"], 2: ["J2"], 3: ["J3"]}, declared=3)
        self.assertEqual(len(result.jobs), 2)
        self.assertEqual(result.shortfall, jobwatch.Shortfall(read=2, stopped_at=2, pages=3))

    def test_the_page_limit_without_a_declared_count_is_reported(self):
        pages = {p: [f"J{p}"] for p in range(1, 10)}
        with mock.patch.object(radancy, "FALLBACK_PAGES", 3):
            result = self._fetch(pages)
        self.assertEqual(len(result.jobs), 3)
        self.assertEqual(result.shortfall, jobwatch.Shortfall(read=3, limit=True))

    def test_a_declared_count_past_the_page_limit_is_followed_in_full(self):
        pages = {p: [f"J{p}"] for p in range(1, 6)}
        with mock.patch.object(radancy, "FALLBACK_PAGES", 3):
            result = self._fetch(pages, declared=5)
        self.assertEqual((len(result.jobs), result.shortfall), (5, None))

    def test_unreadable_rows_count_as_received_and_are_reported_apart(self):
        """A job anchor without a job link can't be read. A second link to a job that
        was read (a "Save" link) is no unreadable row. 3 received, 1 unreadable, on a
        board that stops early or one read in full."""
        page = ["J1", self.anchor("J1", href="#save"), self.anchor("J9", href="#"), "J2"]
        for declared, shortfall in (
                (3, jobwatch.Shortfall(read=3, unreadable=1, stopped_at=2, pages=3)),
                (1, jobwatch.Shortfall(read=3, unreadable=1))):
            with self.subTest(declared=declared):
                result = self._fetch({1: page}, declared)
                self.assertEqual((len(result.jobs), result.error), (2, None))
                self.assertEqual(result.shortfall, shortfall)

    def test_declared_pages_but_no_jobs_fails(self):
        result = self._fetch({}, declared=3)
        self.assertEqual((result.jobs, result.error),
                         ([], "declares 3 pages but returned no postings"))

    def test_an_empty_board_is_a_quiet_success(self):
        for declared in (1, 0, None):
            with self.subTest(declared=declared):
                result = self._fetch({}, declared=declared)
                self.assertEqual((result.jobs, result.error, result.shortfall), ([], None, None))

    def test_a_page_request_that_errors_fails_the_board(self):
        result = self._fetch({1: ["J1"], 2: 503}, declared=3)
        self.assertEqual(result.jobs, [])
        self.assertIn("503", result.error)

    def test_a_full_read_of_the_declared_job_total_reports_nothing(self):
        result = self._fetch({1: ["J1", "J2"], 2: ["J3"]}, declared=2, job_total=3, results_total=3)
        self.assertEqual((len(result.jobs), result.error, result.shortfall), (3, None, None))

    def test_the_total_with_content_pages_is_not_the_job_total(self):
        """McKesson (2026-12): data-total-results="779" counts 65 content pages too
        (data-total-content-results); data-total-job-results="714" is what a full read
        gets."""
        result = self._fetch({1: ["J1", "J2"], 2: ["J3"]}, declared=2, job_total=3, results_total=5)
        self.assertEqual((len(result.jobs), result.shortfall), (3, None))

    def test_fewer_jobs_than_the_declared_job_total_is_reported(self):
        result = self._fetch({1: ["J1", "J2"], 2: ["J3"]}, declared=2, job_total=6, results_total=6)
        self.assertEqual(len(result.jobs), 3)
        self.assertEqual(result.shortfall, jobwatch.Shortfall(read=3, total=6))
        self.assertEqual(jobwatch.gap_text(result.shortfall), "read 3 of 6")

    def test_a_declared_job_total_with_an_early_stop_reports_both(self):
        result = self._fetch({1: ["J1", "J2"]}, declared=3, job_total=6)
        self.assertEqual(result.shortfall,
                         jobwatch.Shortfall(read=2, total=6, stopped_at=2, pages=3))
        self.assertEqual(jobwatch.gap_text(result.shortfall),
                         "read 2 of 6, stopped at page 2 of 3")

    def test_only_a_total_with_content_pages_leaves_the_job_total_unknown(self):
        result = self._fetch({1: ["J1", "J2"]}, declared=3, results_total=9)
        self.assertEqual(result.shortfall, jobwatch.Shortfall(read=2, stopped_at=2, pages=3))

    def test_jobs_outside_a_search_declaring_zero_are_no_gap(self):
        """Moodys (2026-12): an empty category's section declares 0, and the page's
        other job links (another module) are still read."""
        result = self._fetch({1: ["J1", "J2"]}, declared=1, job_total=0, results_total=0)
        self.assertEqual((len(result.jobs), result.error, result.shortfall), (2, None, None))

    def test_a_declared_job_total_but_no_jobs_fails(self):
        for declared in (1, 3):
            with self.subTest(declared=declared):
                result = self._fetch({}, declared=declared, job_total=5, results_total=5)
                self.assertEqual((result.jobs, result.error),
                                 ([], "declares 5 postings but returned none"))


class TestRadancyDescribe(JobPageDescribeCase, unittest.TestCase):
    """The job page carries a JobPosting (Intuit, 2026-12-20)."""

    MODULE = radancy
    BOARD = {"type": "radancy", "url": "https://jobs.intuit.com/search-jobs?orgIds=27595"}
    JOB_URL = "https://jobs.intuit.com/job/california/senior-ai-scientist/27595/104868493264"


class TestICIMSClassic(AdapterTestCase):
    """Classic *.icims.com portal: server-rendered job cards over a 'Page N of M'
    paginated iframe view."""

    def _card(self, jid):
        return (
            '<li class="iCIMS_JobCardItem">'
            f'<a href="https://careersen-acme.icims.com/jobs/{jid}/software-intern/job?in_iframe=1">'
            '<h3>Software Intern</h3></a>'
            '<span class="field-label">Job Locations</span> <span > Toronto, ON </span>'
            '<span>Posted Date</span> <span title="6/25/2026 2:33 PM">2 days ago</span>'
            '</li>')

    def test_pages_via_page_count(self):
        def route(url, **kw):
            pr = kw["params"]["pr"]
            if pr == 0:
                return jresp(text="<p>Page 1 of 2</p>" + self._card("12345"))
            return jresp(text=self._card("67890"))

        jobs, fake = self.run_adapter(
            icims, icims.fetch_icims,
            {"url": "https://careersen-acme.icims.com/jobs/search"},
            [("GET", "careersen-acme.icims.com/jobs/search", route)])
        self.assert_contract(jobs)
        self.assertEqual(len(jobs), 2)  # Page 1 of 2 -> two fetches
        self.assertEqual(jobs[0]["id"], "icims:acme:12345")  # careersen- prefix stripped
        self.assertEqual(jobs[0]["title"], "Software Intern")
        self.assertEqual(jobs[0]["location"], "Toronto, ON")
        self.assertEqual(jobs[0]["posted"], "2026-06-25")
        self.assertEqual(jobs[0]["url"], "https://careersen-acme.icims.com/jobs/12345/software-intern/job")
        self.assertEqual(len([c for c in fake.calls if c[0] == "GET"]), 2)

    def test_login_suffix_stripped(self):
        """iCIMS card hrefs ending in /login should have the suffix removed."""
        card = (
            '<li class="iCIMS_JobCardItem">'
            '<a href="https://students-acme.icims.com/jobs/33306/login">'
            '<h3>Analyst Intern</h3></a>'
            '<span class="field-label">Job Locations</span> <span >Toronto</span>'
            '<span>Posted Date</span> <span title="8/10/2026 1:00 PM">today</span>'
            '</li>')
        jobs, _ = self.run_adapter(
            icims, icims.fetch_icims,
            {"url": "https://students-acme.icims.com/jobs/search"},
            [("GET", "students-acme.icims.com/jobs/search",
              jresp(text=card))])
        self.assertFalse(jobs[0]["url"].endswith("/login"))
        self.assertEqual(jobs[0]["url"], "https://students-acme.icims.com/jobs/33306")

    # Trimmed from live tenants (2026-12): some put the location in the card's
    # additionalFields <dt>/<dd> list instead of the header, under a tenant-chosen
    # label ("Location Name", "City" + "State", "Job Location"). The constant is the
    # map-marker glyph on each location <dt>.
    @staticmethod
    def _header_tag(label, value, marker=True):
        glyph = ('<span class="glyphicons glyphicons-map-marker" aria-hidden="true"></span>\n'
                 if marker else "")
        return ('<div class="iCIMS_JobHeaderTag">\n'
                f'<dt class="iCIMS_JobHeaderField">{glyph}'
                f'<span class="sr-only field-label">{label}</span>\n</dt>\n'
                f'<dd class="iCIMS_JobHeaderData"><span >\n{value}</span>\n</dd>\n</div>\n')

    def _detail_card(self, jid, title, fields=""):
        return ('<li class="iCIMS_JobCardItem">\n'
                '<div class="col-xs-6 header left">\n</div>\n'
                f'<a href="https://careers-acme.icims.com/jobs/{jid}/x/job?in_iframe=1">'
                f'<h3 >\n{title}</h3></a>\n'
                '<div class="col-xs-12 additionalFields">\n<dl class="iCIMS_JobHeaderGroup">\n'
                f'{fields}'
                + self._header_tag("Category", "Engineering", marker=False) +
                '</dl>\n</div>\n</li>')

    def test_location_from_map_marker_fields(self):
        cards = (self._detail_card("1", "Analyst", self._header_tag("Location Name", "Duluth MN"))
                 + self._detail_card("2", "Designer", self._header_tag("City", "Chicago")
                                     + self._header_tag("State", "IL")))
        jobs, _ = self.run_adapter(
            icims, icims.fetch_icims, {"url": "https://careers-acme.icims.com/jobs/search"},
            [("GET", "careers-acme.icims.com/jobs/search", jresp(text=cards))])
        self.assertEqual([j["location"] for j in jobs], ["Duluth MN", "Chicago, IL"])

    def test_blank_header_location_falls_through_to_map_marker(self):
        card = self._detail_card("1", "Analyst", self._header_tag("City", "Ottawa")).replace(
            '<div class="col-xs-6 header left">\n</div>',
            '<div class="col-xs-6 header left">\n'
            '<span class="sr-only field-label">Location</span>\n<span >\n </span>\n</div>')
        jobs, _ = self.run_adapter(
            icims, icims.fetch_icims,
            {"url": "https://careers-acme.icims.com/jobs/search", "title_ok": lambda t: False},
            [("GET", "careers-acme.icims.com/jobs/search", jresp(text=card))])
        self.assertEqual(jobs[0]["location"], "Ottawa")

    def test_map_marker_match_stays_within_its_field(self):
        """A location <dd> shape the parser doesn't read must give a blank, not let
        the match run on into the next field (here Category) and report that."""
        odd = self._header_tag("City", "Ottawa").replace(
            "<span >\nOttawa</span>", "<div>Ottawa</div>")
        jobs, _ = self.run_adapter(
            icims, icims.fetch_icims,
            {"url": "https://careers-acme.icims.com/jobs/search", "title_ok": lambda t: False},
            [("GET", "careers-acme.icims.com/jobs/search",
              jresp(text=self._detail_card("1", "Analyst", odd)))])
        self.assertEqual(jobs[0]["location"], "")

    # FGF Brands: the card carries no location field at all; only the job page does.
    DETAIL_PAGE = ('<dl class="iCIMS_JobHeaderGroup">\n'
                   + _header_tag.__func__("Job Locations", "CA-ON-Greater Toronto Area")
                   + '</dl>')

    def _no_location_board(self, title_ok, detail_html=None):
        return self.run_adapter(
            icims, icims.fetch_icims,
            {"url": "https://careers-acme.icims.com/jobs/search", "title_ok": title_ok},
            [("GET", "careers-acme.icims.com/jobs/search",
              jresp(text=self._detail_card("29545", "AI Engineer Co-op"))),
             ("GET", "careers-acme.icims.com/jobs/29545/",
              jresp(text=detail_html or self.DETAIL_PAGE))])

    def test_location_falls_back_to_job_page(self):
        jobs, fake = self._no_location_board(lambda t: True)
        self.assertEqual(jobs[0]["location"], "CA-ON-Greater Toronto Area")
        detail = [c for c in fake.calls if "/jobs/29545/" in c[1]]
        self.assertEqual(len(detail), 1)
        self.assertEqual(detail[0][2].get("params"), {"in_iframe": "1"})

    def test_job_page_fallback_reads_json_ld(self):
        ld = ('<script type="application/ld+json">{"@type":"JobPosting","jobLocation":[{"@type":"Place",'
              '"address":{"addressLocality":"Greater Toronto Area","addressRegion":"ON",'
              '"addressCountry":"CA","streetAddress":"UNAVAILABLE"}}]}</script>')
        jobs, _ = self._no_location_board(lambda t: True, detail_html=ld)
        self.assertEqual(jobs[0]["location"], "Greater Toronto Area, ON, CA")

    def test_json_ld_plain_text_locations(self):
        """schema.org allows jobLocation and address to be plain text."""
        for ld_loc in ('{"address":"Toronto, ON"}', '["Toronto, ON"]'):
            with self.subTest(ld_loc=ld_loc):
                ld = ('<script type="application/ld+json">'
                      f'{{"@type":"JobPosting","jobLocation":{ld_loc}}}</script>')
                jobs, _ = self._no_location_board(lambda t: True, detail_html=ld)
                self.assertEqual(jobs[0]["location"], "Toronto, ON")

    def test_json_ld_named_address_parts(self):
        """addressCountry/addressRegion may be objects carrying a name."""
        ld = ('<script type="application/ld+json">{"@type":"JobPosting","jobLocation":'
              '{"address":{"addressLocality":"Toronto",'
              '"addressRegion":{"@type":"State","name":"ON"},'
              '"addressCountry":{"@type":"Country","name":"CA"}}}}</script>')
        jobs, _ = self._no_location_board(lambda t: True, detail_html=ld)
        self.assertEqual(jobs[0]["location"], "Toronto, ON, CA")

    def test_json_ld_script_and_wrapper_variants(self):
        posting = '{"@type":"JobPosting","jobLocation":{"address":"Toronto, ON"}}'
        variants = {
            "attributed tag": f"<script nonce='abc' type='application/ld+json'>{posting}</script>",
            "top-level array": f'<script type="application/ld+json">[{posting}]</script>',
            "@graph": f'<script type="application/ld+json">{{"@graph":[{posting}]}}</script>',
        }
        for name, ld in variants.items():
            with self.subTest(name):
                jobs, _ = self._no_location_board(lambda t: True, detail_html=ld)
                self.assertEqual(jobs[0]["location"], "Toronto, ON")

    def test_job_page_skipped_when_title_cannot_pass(self):
        jobs, fake = self._no_location_board(lambda t: False)
        self.assertEqual(jobs[0]["location"], "")
        self.assertFalse([c for c in fake.calls if "/jobs/29545/" in c[1]])


class TestSuccessFactorsClassic(AdapterTestCase):
    """Classic RMK tile scrape — reached when the modern API page-0 POST fails."""

    TILES = (
        '<li class="job-tile job-id-12345" data-url="/job/Toronto-ON/12345/">'
        '<span class="section-title title">Software Intern</span>'
        '<span class="job-location">Toronto, ON</span></li>')

    def test_falls_back_and_parses_tiles(self):
        jobs, fake = self.run_adapter(
            successfactors, successfactors.fetch_successfactors,
            {"name": "Acme", "url": "https://careers.acme.com/search/"},
            [("GET", "careers.acme.com/search",                             # warm-up, total
              jresp(text=self._search_page(1))),
             ("POST", "/services/recruiting/v1/jobs", jresp(status=404)),   # not modern
             ("GET", "tile-search-results", jresp(text=self.TILES))])
        self.assert_contract(jobs)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["id"], "sf:careers.acme.com:12345")
        self.assertEqual(jobs[0]["title"], "Software Intern")
        self.assertEqual(jobs[0]["location"], "Toronto, ON")
        self.assertTrue(any("tile-search-results" in c[1] for c in fake.calls))

    def test_html_escaped_data_url_is_unescaped(self):
        """The tile writes its link HTML-escaped (`&amp;` for a title's `&`, #164): the
        job URL, and the city a tile with no location is read from, use `&`. The id
        comes from the tile's class, so it is unchanged."""
        tiles = (
            '<li class="job-tile job-id-1291881847" data-url="/job/Toronto-Co-op-'
            'Student%2C-Strategy-&amp;-Transformation-ON-M4P-1E4/1291881847/">'
            '<span class="section-title title">Co-op Student, Strategy &amp; '
            'Transformation</span><span class="job-location">Toronto, ON</span></li>'
            '<li class="job-tile job-id-42" data-url="/job/Saint-Jean-&amp;-Co-QC/42/">'
            '<span class="section-title title">R&amp;D Intern</span></li>')
        jobs, _ = self.run_adapter(
            successfactors, successfactors.fetch_successfactors,
            {"name": "OEB", "url": "https://careers.oeb.ca/search/"},
            [("GET", "careers.oeb.ca/search", jresp(text=self._search_page(2))),
             ("POST", "/services/recruiting/v1/jobs", jresp(status=404)),
             ("GET", "tile-search-results", jresp(text=tiles))])
        self.assert_contract(jobs)
        by_id = {j["id"]: j for j in jobs}
        self.assertEqual(set(by_id), {"sf:careers.oeb.ca:1291881847", "sf:careers.oeb.ca:42"})
        self.assertEqual(
            by_id["sf:careers.oeb.ca:1291881847"]["url"],
            "https://careers.oeb.ca/job/Toronto-Co-op-Student%2C-Strategy-&-Transformation"
            "-ON-M4P-1E4/1291881847/")
        no_location = by_id["sf:careers.oeb.ca:42"]
        self.assertEqual(no_location["url"], "https://careers.oeb.ca/job/Saint-Jean-&-Co-QC/42/")
        self.assertEqual(no_location["location"], "Saint, QC")

    @staticmethod
    def _tile(i):
        return (f'<li class="job-tile job-id-{i}" data-url="/job/Toronto-ON/{i}/">'
                f'<span class="section-title title">Job {i}</span>'
                f'<span class="job-location">Toronto, ON</span></li>')

    @staticmethod
    def _search_page(total):
        return ('<span class="paginationLabel" aria-label="Results 1 – 10">'
                f'Results <b>1 – 10</b> of <b>{total:,}</b></span>')

    def _fetch_tiles(self, tiles, total=30, later_total=None,
                     url="https://careers.acme.com/search/", search_page=None):
        """A classic board: the modern API 404s, `tiles(startrow, sort)` answers each
        tile request, and the search page (rendered by `search_page(total)`)
        declares `total` until the first tile request, then `later_total` (the
        board changed mid-fetch)."""
        render = search_page or self._search_page
        paged = []

        def search(u, **kw):
            return jresp(text=render(
                later_total if paged and later_total is not None else total))

        def tile_page(u, **kw):
            paged.append(u)
            q = parse_qs(urlparse(u).query)
            sort = (q.get("sortColumn", [""])[0], q.get("sortDirection", [""])[0])
            ids = tiles(int(q["startrow"][0]), sort)
            return jresp(text="".join(self._tile(i) for i in ids))

        return self.run_adapter(
            successfactors, successfactors.fetch_successfactors,
            {"name": "Acme", "url": url},
            [("POST", "/services/recruiting/v1/jobs", jresp(status=404)),
             ("GET", "tile-search-results", tile_page),
             ("GET", "careers.acme.com", search)])

    @staticmethod
    def _windowed(start, sort, total=30, size=10):
        """Live RMK breaks sort ties per startrow window, so overlapping windows
        disagree: by date (desc, also the default order) the page at 10 repeats 5-9
        and 15-19 never shows. Past the end the server wraps to page 0 instead of
        answering empty (Nestle)."""
        if start >= total:
            start = 0
        if sort in (("referencedate", "desc"), ("", "")) and start == 10:
            return range(5, 15)
        return range(start, min(start + size, total))

    @staticmethod
    def _ids(jobs):
        return sorted(int(j["id"].rsplit(":", 1)[1]) for j in jobs)

    def test_window_dependent_order_still_returns_every_job(self):
        jobs, _ = self._fetch_tiles(self._windowed)
        self.assert_contract(jobs)
        self.assertEqual(self._ids(jobs), list(range(30)))

    def test_more_results_layout_declares_total_in_its_config(self):
        """The "More results" layout has no pagination label; its embedded config
        declares the count instead (live DynaTrace, Descartes)."""
        def config_page(total):
            return ('j2w.SearchResults.init({ apiEndpoint: "tile-search-results", '
                    f'jobRecordsPerPage: parseInt("10"), '
                    f'jobRecordsFound: parseInt("{total}") }});')
        jobs, _ = self._fetch_tiles(self._windowed, search_page=config_page)
        self.assertEqual(self._ids(jobs), list(range(30)))

    def test_board_shrinking_mid_fetch_is_complete(self):
        """Job 29 is taken down after the first total was read: the re-read total
        (29) is met, so the board passes after one sort order."""
        orders = []

        def shrunk(start, sort):
            orders.append(sort)
            return range(start, min(start + 10, 29)) if start < 29 else range(10)
        jobs, _ = self._fetch_tiles(shrunk, later_total=29)
        self.assertEqual(self._ids(jobs), list(range(29)))
        self.assertEqual(set(orders), {("referencedate", "desc")})

    def test_total_is_read_from_the_boards_search_page(self):
        """The total lives only on the search page, filtered like the board, so a
        root or subsite board URL is mapped onto its search page, query kept."""
        cases = {
            "https://careers.acme.com": "https://careers.acme.com/search/",
            "https://careers.acme.com/sub.acme.com/search":
                "https://careers.acme.com/sub.acme.com/search/",
            "https://careers.acme.com/SearchJobs/?q=&optionsFacetsDD_country=CA":
                "https://careers.acme.com/search/?q=&optionsFacetsDD_country=CA",
        }
        for board_url, search_url in cases.items():
            with self.subTest(board_url):
                jobs, fake = self._fetch_tiles(self._windowed, url=board_url)
                gets = [c[1] for c in fake.calls if c[0] == "GET"]
                self.assertIn(search_url, gets)
                self.assertEqual(len(jobs), 30)
                if "?" in board_url:
                    self.assertTrue(all("optionsFacetsDD_country=CA" in u
                                        for u in gets if "tile-search-results" in u))

    def test_total_vanishing_mid_fetch_fails_the_board(self):
        """A re-read that declares nothing can't vouch for the 25 jobs collected."""
        def skipping(start, sort):
            return range(5, 15) if start == 10 else self._windowed(start, sort)
        def vanishing(total):  # declares 30, then nothing
            return self._search_page(total) if total else "no results"
        with self.assertRaisesRegex(RuntimeError, "no total"):
            self._fetch_tiles(skipping, later_total=0, search_page=vanishing)

    def test_failed_tile_page_fails_the_board(self):
        def flaky(start, sort):
            if start == 10:
                raise RuntimeError("HTTP 500")
            return self._windowed(start, sort)
        with self.assertRaisesRegex(RuntimeError, "HTTP 500"):
            self._fetch_tiles(flaky)

    def _fetch_unlabelled(self, tiles):
        """A search page with no pagination label, and tile pages answering `tiles`."""
        return self.run_adapter(
            successfactors, successfactors.fetch_successfactors,
            {"name": "Acme", "url": "https://careers.acme.com/search/"},
            [("POST", "/services/recruiting/v1/jobs", jresp(status=404)),
             ("GET", "tile-search-results", jresp(text=tiles)),
             ("GET", "careers.acme.com/search", jresp(text="no results"))])

    def test_empty_search_without_total_is_an_empty_board(self):
        """An empty search renders no pagination label (live Scotiabank, no hits)."""
        jobs, _ = self._fetch_unlabelled("")
        self.assertEqual(jobs, [])

    def test_tiles_without_declared_total_fail_the_board(self):
        """Tiles with no total to check them against can't be shown complete."""
        with self.assertRaisesRegex(RuntimeError, "declares no total"):
            self._fetch_unlabelled(self.TILES)


class TestSuccessFactorsClassicShortfall(unittest.TestCase):
    """What the classic tile path reports about how much of a board it read, through
    make_fetcher's fetch_board (#111): a board still short after its last sort order
    keeps its jobs and reports the gap, instead of failing."""

    BOARD = {"name": "Acme", "type": "successfactors", "url": "https://careers.acme.com/search/"}
    _tile = staticmethod(TestSuccessFactorsClassic._tile)
    _windowed = staticmethod(TestSuccessFactorsClassic._windowed)
    GARBLED = '<li class="job-tile job-id-77"><span>no link, no title</span></li>'

    def _fetch(self, tiles, total=30):
        """`tiles(startrow, sort)` answers each tile request: ids for tiles, a markup
        string as itself, or an HTTP status. The search page declares `total`."""
        def tile_page(u, **kw):
            q = parse_qs(urlparse(u).query)
            got = tiles(int(q["startrow"][0]),
                        (q["sortColumn"][0], q["sortDirection"][0]))
            if isinstance(got, int):
                return jresp(status=got)
            return jresp(text="".join(t if isinstance(t, str) else self._tile(t) for t in got))
        return faults.fetch_offline(self.BOARD, [
            ("POST", "/services/recruiting/v1/jobs", jresp(status=404)),
            ("GET", "tile-search-results", tile_page),
            ("GET", "careers.acme.com",
             jresp(text=TestSuccessFactorsClassic._search_page(total)))])

    def test_empty_later_pages_end_each_sort_and_the_gap_is_reported(self):
        result = self._fetch(lambda start, sort: range(10) if start == 0 else [])
        self.assertIsNone(result.error)
        self.assertEqual(len(result.jobs), 10)
        self.assertEqual(result.shortfall, jobwatch.Shortfall(read=10, total=30))

    def test_jobs_missing_under_every_sort_are_kept_and_reported(self):
        """No order ever shows 15-19: the 25 jobs read are kept against the 30 declared."""
        def skipping(start, sort):
            return range(5, 15) if start == 10 else self._windowed(start, sort)
        result = self._fetch(skipping)
        self.assertEqual((len(result.jobs), result.error), (25, None))
        self.assertEqual(result.shortfall, jobwatch.Shortfall(read=25, total=30))

    def test_full_read_reports_nothing(self):
        result = self._fetch(lambda start, sort: range(start, min(start + 10, 30)))
        self.assertEqual((len(result.jobs), result.error, result.shortfall), (30, None, None))

    def test_a_board_completed_by_a_later_sort_reports_nothing(self):
        """By date, descending, 15-19 never show; the next order finds them."""
        result = self._fetch(self._windowed)
        self.assertEqual((len(result.jobs), result.error, result.shortfall), (30, None, None))

    def test_unreadable_tiles_count_as_received_and_are_reported_apart(self):
        """One tile can't be parsed. It is met again under every sort order but is one
        row: a gap of 1 against 4, or none against 3, and 1 unreadable either way."""
        for total in (4, 3):
            with self.subTest(total=total):
                result = self._fetch(lambda start, sort: [1, 2, self.GARBLED] if start == 0
                                     else [], total=total)
                self.assertIsNone(result.error)
                self.assertEqual(len(result.jobs), 2)
                self.assertEqual(result.shortfall,
                                 jobwatch.Shortfall(read=3, total=total, unreadable=1))

    def test_an_unreadable_tile_whose_markup_changes_between_sorts_counts_once(self):
        def tiles(start, sort):
            return [1, 2, self.GARBLED.replace("job-tile", f"job-tile {sort[0]}")] \
                if start == 0 else []
        result = self._fetch(tiles, total=4)
        self.assertEqual(result.shortfall, jobwatch.Shortfall(read=3, total=4, unreadable=1))

    def test_declared_postings_but_none_returned_fails(self):
        result = self._fetch(lambda start, sort: [], total=5)
        self.assertEqual(result.jobs, [])
        self.assertEqual(result.error, "declares 5 postings but returned none")

    def test_a_tile_page_that_errors_fails(self):
        result = self._fetch(lambda start, sort: 500 if start == 10 else range(start, start + 10))
        self.assertEqual((result.jobs, result.error), ([], "HTTP 500"))


class TestSuccessFactorsDescribe(AdapterTestCase):
    """The inbox's description hook reads the job page's schema.org microdata: neither
    product's job page has ld+json. Each `itemprop="description"` element is one section
    of the description; a classic page has one, a modern page several (OPG, CN,
    2026-12-20)."""

    BOARD = {"type": "successfactors", "url": "https://jobs.acme.com/search/"}
    CLASSIC_URL = "https://jobs.acme.com/job/Toronto-Data-Intern-ON/1291861147/"
    MODERN_URL = "https://jobs.acme.com/job/Data%20Intern/58354-en_GB"

    # Classic RMK (Hydro One, OEB): one description, its text in an inner span with
    # spans of its own, then other microdata that isn't the description.
    CLASSIC = (
        '<div class="jobDisplayShell" itemscope="itemscope" '
        'itemtype="http://schema.org/JobPosting">'
        '<meta itemprop="hiringOrganization" content="Acme">'
        '<h1 id="job-title" itemprop="title">Data Intern</h1>'
        '<span xml:lang="en-US" lang="en-US" itemprop="description" '
        'data-careersite-propertyid="description" class="rtltextaligneligible">'
        '<span class="jobdescription"><p><strong><span contenteditable="false">52454</span>'
        ' - <span contenteditable="false">Toronto</span></strong></p>'
        '<p>Build things &amp; ship.</p><ul><li>Python</li></ul></span></span>'
        '<span itemprop="industry">Energy</span></div>')

    # Career Site Builder (OPG): three sections, each its own span; the first is bare
    # text, which must not run into the next.
    MODERN = (
        '<div class="jobDisplayShell" itemscope="itemscope">'
        '<span itemprop="title">Data Intern</span>'
        '<span itemprop="description" class="rtltextaligneligible">'
        '<strong>Posting End Date: </strong>08/01/2027</span>'
        '<div class="joblayouttoken"><span itemprop="description">'
        '<div><H2 style="font-size:1.0em"><b>Job Overview</b></H2><div><br>Lead the network.'
        '</div></div></span></div>'
        '<span itemprop="description"><p>About Acme.</p></span></div>')

    def job(self, url):
        return {"id": "sf:jobs.acme.com:1", "title": "Data Intern", "location": "Toronto",
                "posted": "", "url": url, "company": "Acme"}

    def describe(self, job, rules):
        with fakehttp.offline(common, rules) as fake:  # the page comes via job_page_html
            return successfactors.describe(job, self.BOARD), fake

    def test_classic_job_page(self):
        text, fake = self.describe(self.job(self.CLASSIC_URL),
                                   [("GET", self.CLASSIC_URL, jresp(text=self.CLASSIC))])
        self.assertEqual(text, "52454 - Toronto\n\nBuild things & ship.\n\n- Python")
        self.assertEqual([c[1] for c in fake.calls], [self.CLASSIC_URL])

    def test_modern_job_page_joins_its_sections(self):
        text, fake = self.describe(self.job(self.MODERN_URL),
                                   [("GET", self.MODERN_URL, jresp(text=self.MODERN))])
        self.assertEqual(text, "Posting End Date: 08/01/2027\n\nJob Overview\n\n"
                               "Lead the network.\n\nAbout Acme.")
        self.assertEqual([c[1] for c in fake.calls], [self.MODERN_URL])

    def test_page_without_a_description_is_blank(self):
        """A closed posting: CSB serves its job page with no description, classic RMK
        redirects to an error page (OPG, Hydro One, 2026-12-20)."""
        page = '<html><title>Job Details</title><meta name="description" content="Jobs"></html>'
        text, _ = self.describe(self.job(self.MODERN_URL),
                                [("GET", self.MODERN_URL, jresp(text=page))])
        self.assertEqual(text, "")

    def test_meta_description_is_not_a_section(self):
        """A void element has no content to read; it must not swallow the page after it."""
        page = ('<meta itemprop="description" content="Short blurb">'
                '<span itemprop="description"><p>The posting.</p></span>')
        text, _ = self.describe(self.job(self.MODERN_URL),
                                [("GET", self.MODERN_URL, jresp(text=page))])
        self.assertEqual(text, "The posting.")

    def test_undeclared_charset_reads_as_utf8(self):
        page = '<span itemprop="description"><p>Poste à Montréal</p></span>'
        text, _ = self.describe(self.job(self.MODERN_URL), [
            ("GET", self.MODERN_URL, jresp(body=page.encode(),
                                           headers={"Content-Type": "text/html"}))])
        self.assertEqual(text, "Poste à Montréal")

    def test_failing_page_raises(self):
        """The inbox step treats a raised error as "not fetched"."""
        with self.assertRaises(RuntimeError):  # FakeResponse.raise_for_status
            self.describe(self.job(self.CLASSIC_URL),
                          [("GET", self.CLASSIC_URL, jresp(status=404))])

    def test_job_with_the_board_url_is_blank_without_a_request(self):
        """make_job gives a posting with no link of its own the board's URL: that page
        is the listing, not the job's."""
        text, fake = self.describe(self.job(self.BOARD["url"]), [])
        self.assertEqual((text, fake.calls), ("", []))


class TestJazzHR(AdapterTestCase):
    """HTML-scraped JazzHR board at <tenant>.applytojob.com/apply/jobs."""

    PAGE = (
        '<tr id="row_job_20260710175648_AAABBBCCC" class="resumator_even_row">'
        '<td><a class="job_title_link" href="/apply/jobs/details/hKQA66W5Ad?&">'
        'Software Intern &amp; Co-op</a>'
        '<br /><span class="resumator_department">Engineering</span></td>'
        '<td>\n\t\t\t\t\tToronto, ON, Canada\t\t\t\t\t</td>'
        '</tr>'
        '<tr id="row_job_20260601120000_DDDEEEFFF" class="resumator_odd_row">'
        '<td><a class="job_title_link" href="/apply/jobs/details/XcUOPF2PGf?&">'
        'Data Co-op</a>'
        '<br /><span class="resumator_department">Analytics</span></td>'
        '<td>\n\t\t\t\t\tRemote\t\t\t\t\t</td>'
        '</tr>'
    )

    def test_normalizes_and_parses_date(self):
        jobs, _ = self.run_adapter(
            jazzhr, jazzhr.fetch_jazzhr,
            {"name": "Acme", "url": "https://acme.applytojob.com/apply"},
            [("GET", "acme.applytojob.com/apply/jobs", jresp(text=self.PAGE))])
        self.assert_contract(jobs)
        self.assertEqual(len(jobs), 2)
        j = jobs[0]
        self.assertEqual(j["id"], "jazzhr:acme:hKQA66W5Ad")
        self.assertEqual(j["title"], "Software Intern & Co-op")
        self.assertEqual(j["location"], "Toronto, ON, Canada")
        self.assertEqual(j["posted"], "2026-07-10")
        self.assertEqual(j["url"],
                         "https://acme.applytojob.com/apply/jobs/details/hKQA66W5Ad")
        self.assertEqual(j["company"], "Acme")
        self.assertEqual(jobs[1]["id"], "jazzhr:acme:XcUOPF2PGf")
        self.assertEqual(jobs[1]["location"], "Remote")
        self.assertEqual(jobs[1]["posted"], "2026-06-01")


class TestJazzHRDescribe(JobPageDescribeCase, unittest.TestCase):
    """The job page carries a JobPosting (Rodan Energy Solutions, 2026-12-20)."""

    MODULE = jazzhr
    BOARD = {"type": "jazzhr", "url": "https://rodanenergysolutionsinc.applytojob.com/apply"}
    JOB_URL = "https://rodanenergysolutionsinc.applytojob.com/apply/jobs/details/cqdxnEZFeY"


class TestAvature(AdapterTestCase):
    """HTML-scraped Avature portal — article template (city/state/country and
    plain-text location variants) and table template, with offset pagination."""

    # Article template: page 1 uses nested city/state/country spans;
    # page 2 uses plain-text location and a different ID span name.
    ART_P1 = (
        '<article class="article article--result 1" id="article--1">'
        '<h3 class="article__header__text__title title--h3">'
        '<a class="link" href="https://jobs.acme.com/en_US/careers/JobDetail/12345">'
        'Software Intern &amp; Co-op'
        '</a></h3>'
        '<span class="list-item-location">'
        '<span class="list-item-jobCity">Toronto</span>'
        '<span class="separator">, </span>'
        '<span class="list-item-jobState">Ontario</span>'
        '<span class="separator">, </span>'
        '<span class="list-item-jobCountry">Canada</span>'
        '</span>'
        '<span class="list-item-jobId">Job ID: 12345</span>'
        '</article>'
        '<li class="list-controls__pagination__item paginationNextLink">'
        '<a href="https://jobs.acme.com/en_US/careers/SearchJobs/'
        '?folderRecordsPerPage=6&amp;folderOffset=6">Next &gt;&gt;</a>'
        '</li>'
    )

    ART_P2 = (
        '<article class="article article--result article--non-toggle" id="article--1">'
        '<h3 class="article__header__text__title title--04">'
        '<a class="link link_result" href="https://jobs.acme.com/en_US/careers/JobDetail/67890">'
        'Data Intern'
        '</a></h3>'
        '<span class="list-item-location">Remote, Canada</span>'
        '<span class="list-item-id">Role ID 67890</span>'
        '</article>'
    )

    # Table template: two rows with data-map="job-detail-link".
    TABLE_PAGE = (
        '<tr>'
        '<th scope="row">'
        '<a class="link fw--500" data-map="job-detail-link" '
        'href="https://careers.bank.com/en_CA/careers/JobDetail/Finance-Intern/11111">'
        'Finance Intern'
        '</a>'
        '</th>'
        '<td>\n    Montreal, Quebec\n</td>'
        '</tr>'
        '<tr>'
        '<th scope="row">'
        '<a class="link fw--500" data-map="job-detail-link" '
        'href="https://careers.bank.com/en_CA/careers/JobDetail/Data-Analyst/22222">'
        'Data Analyst Intern'
        '</a>'
        '</th>'
        '<td>Toronto, Ontario</td>'
        '</tr>'
    )

    def test_article_template_paginates(self):
        def route(url, **kw):
            return jresp(text=self.ART_P1 if "folderOffset" not in url else self.ART_P2)

        jobs, fake = self.run_adapter(
            avature, avature.fetch_avature,
            {"name": "Acme", "url": "https://jobs.acme.com/en_US/careers/SearchJobs/"},
            [("GET", "jobs.acme.com", route)])
        self.assert_contract(jobs)
        self.assertEqual(len(jobs), 2)

        j0 = jobs[0]
        self.assertEqual(j0["id"], "avature:jobs.acme.com:12345")
        self.assertEqual(j0["title"], "Software Intern & Co-op")
        self.assertEqual(j0["location"], "Toronto, Ontario, Canada")
        self.assertEqual(j0["posted"], "")
        self.assertEqual(j0["url"], "https://jobs.acme.com/en_US/careers/JobDetail/12345")
        self.assertEqual(j0["company"], "Acme")

        j1 = jobs[1]
        self.assertEqual(j1["id"], "avature:jobs.acme.com:67890")
        self.assertEqual(j1["title"], "Data Intern")
        self.assertEqual(j1["location"], "Remote, Canada")
        self.assertEqual(j1["url"], "https://jobs.acme.com/en_US/careers/JobDetail/67890")
        self.assertGreaterEqual(
            len([c for c in fake.calls if c[0] == "GET"]), 2,
            "should have fetched at least 2 pages")

    def test_table_template(self):
        jobs, _ = self.run_adapter(
            avature, avature.fetch_avature,
            {"name": "Bank", "url": "https://careers.bank.com/en_CA/careers/searchjobs/"},
            [("GET", "careers.bank.com", jresp(text=self.TABLE_PAGE))])
        self.assert_contract(jobs)
        self.assertEqual(len(jobs), 2)
        self.assertEqual(jobs[0]["id"], "avature:careers.bank.com:11111")
        self.assertEqual(jobs[0]["title"], "Finance Intern")
        self.assertEqual(jobs[0]["location"], "Montreal, Quebec")
        self.assertEqual(jobs[0]["company"], "Bank")
        self.assertEqual(jobs[1]["id"], "avature:careers.bank.com:22222")
        self.assertEqual(jobs[1]["location"], "Toronto, Ontario")

    @staticmethod
    def _subtitle_article(job_id, subtitle):
        return (
            '<article class="article article--result">'
            '<div class="article__header"><div class="article__header__text">'
            '<h3 class="article__header__text__title article__header__text__title--5">'
            f'<a href="https://careers.acme.com/en_US/careers/JobDetail/Role/{job_id}">'
            '\n    Role\n</a></h3>'
            f'<div class="article__header__text__subtitle">{subtitle}</div>'
            '</div></div></article>'
        )

    def _page_locations(self, page):
        jobs, _ = self.run_adapter(
            avature, avature.fetch_avature,
            {"name": "Acme", "url": "https://careers.acme.com/en_US/careers"},
            [("GET", "careers.acme.com", jresp(text=page))])
        self.assert_contract(jobs)
        self.assertEqual(jobs[0]["id"], "avature:careers.acme.com:60000")
        return [j["location"] for j in jobs]

    def _subtitle_locations(self, *subtitles):
        return self._page_locations("".join(
            self._subtitle_article(str(60000 + i), s) for i, s in enumerate(subtitles)))

    def test_subtitle_dot_separated_location(self):
        # Lululemon: one unlabelled span, "Country · State · City".
        locs = self._subtitle_locations(
            '<span>\n  Canada  ·  British Columbia  ·  Vancouver  \n</span>',
            '<span> Mexico · Guanajuato · Le&oacute;n, Guanajuato </span>')
        self.assertEqual(locs, ["Canada, British Columbia, Vancouver",
                                "Mexico, Guanajuato, León, Guanajuato"])

    def test_subtitle_labelled_location_fields(self):
        # Xerox: an unlabelled "Ref #" span, then labelled <p> fields.
        locs = self._subtitle_locations(
            '<span>\n Ref #20041997\n</span>'
            '<p><span class="text--bold">City:</span> Bristol</p>'
            '<p><span class="text--bold">Department:</span> Engineering</p>'
            '<p><span class="text--bold">State/Province:</span> Bristol</p>'
            '<p><span class="text--bold">Country:</span> United Kingdom</p>')
        self.assertEqual(locs, ["Bristol, Bristol, United Kingdom"])

    def test_subtitle_reference_span_is_not_a_location(self):
        locs = self._subtitle_locations(
            '<span> Ref #20041997 </span>',
            '<span> 20041997 </span>',
            '<span> Ref #20041997 </span>'
            '<p><span class="text--bold">Department:</span> Engineering</p>')
        self.assertEqual(locs, ["", "", ""])

    def test_subtitle_country_only_field(self):
        locs = self._subtitle_locations(
            '<span> Ref #20038447 </span>'
            '<p><span class="text--bold">Country:</span> Philippines</p>')
        self.assertEqual(locs, ["Philippines"])

    def test_subtitle_label_must_be_a_location_label(self):
        # "Job Location Type" contains "Location" but is not a location field,
        # and must not block the unlabelled span either.
        locs = self._subtitle_locations(
            '<span> Canada · Ontario · Toronto </span>'
            '<p><span class="text--bold">Job Location Type:</span> Hybrid</p>')
        self.assertEqual(locs, ["Canada, Ontario, Toronto"])

    def test_subtitle_reference_shapes(self):
        locs = self._subtitle_locations(
            '<span> Req 12345 </span>',
            '<span> Job ID: 12345 </span>',
            '<span> Brazil · Sao Paulo #2 </span>')
        self.assertEqual(locs, ["", "", "Brazil, Sao Paulo #2"])

    def test_list_item_location_wins_over_subtitle(self):
        page = self._subtitle_article(
            "60000", '<span> Mexico · Guanajuato · Leon </span>'
        ).replace('</article>',
                  '<span class="list-item-location">Toronto, Canada</span></article>')
        jobs, _ = self.run_adapter(
            avature, avature.fetch_avature,
            {"name": "Acme", "url": "https://careers.acme.com/en_US/careers"},
            [("GET", "careers.acme.com", jresp(text=page))])
        self.assertEqual(jobs[0]["location"], "Toronto, Canada")

    def _field_locations(self, *field_sets, subtitle=""):
        """Locations of one article per item of `field_sets`, each item the HTML
        inside its list-item-location span (or None for no such span)."""
        def article(i, fields):
            html = self._subtitle_article(str(60000 + i), subtitle)
            if fields is None:
                return html
            return html.replace(
                '</article>', f'<span class="list-item-location">{fields}</span></article>')
        return self._page_locations(
            "".join(article(i, fields) for i, fields in enumerate(field_sets)))

    STATE_SPAN = '<span class="list-item-jobState">Ontario</span>'
    COUNTRY_SPAN = '<span class="list-item-jobCountry">Canada</span>'
    SEP_SPAN = '<span class="separator">, </span>'

    def test_empty_or_missing_city_keeps_state_and_country(self):
        # #123: the state and country were read only when the city had text.
        locs = self._field_locations(
            f'<span class="list-item-jobCity"></span>{self.SEP_SPAN}'
            f'{self.STATE_SPAN}{self.SEP_SPAN}{self.COUNTRY_SPAN}',
            f'{self.STATE_SPAN}{self.SEP_SPAN}{self.COUNTRY_SPAN}',
            f'<span class="list-item-jobCity"> </span>{self.SEP_SPAN}'
            f'{self.STATE_SPAN}{self.SEP_SPAN}{self.COUNTRY_SPAN}')
        self.assertEqual(locs, ["Ontario, Canada"] * 3)

    def test_state_or_country_alone(self):
        locs = self._field_locations(
            f'<span class="list-item-jobCity"></span>{self.SEP_SPAN}{self.STATE_SPAN}',
            self.COUNTRY_SPAN,
            f'<span class="list-item-jobCity"> </span>{self.SEP_SPAN}'
            f'<span class="list-item-jobState"> </span>{self.SEP_SPAN}{self.COUNTRY_SPAN}')
        self.assertEqual(locs, ["Ontario", "Canada", "Canada"])

    def test_no_location_fields_falls_back_to_text_then_subtitle(self):
        subtitle = '<span> Mexico · Guanajuato · Leon </span>'
        locs = self._field_locations(
            'Remote, Canada',
            'Remote, Canada<span class="list-item-jobCity"> </span>',
            f'<span class="list-item-jobCity"> </span>{self.SEP_SPAN}'
            '<span class="list-item-jobCountry"></span>',
            None,
            subtitle=subtitle)
        self.assertEqual(locs, ["Remote, Canada"] * 2 + ["Mexico, Guanajuato, Leon"] * 2)

    def test_location_fields_decoded_once(self):
        locs = self._field_locations(
            '<span class="list-item-jobState">Qu&eacute;bec</span>'
            '<span class="list-item-jobCountry">A &amp;amp; B</span>',
            'Saint-J&eacute;r&ocirc;me &amp;amp; area')
        self.assertEqual(locs, ["Québec, A &amp; B", "Saint-Jérôme &amp; area"])

    @staticmethod
    def _portal_page(name, url_path, page, body):
        return (
            f'<meta name="avature.portal.name" content="{name}"/>'
            f'<meta name="avature.portal.urlPath" content="{url_path}"/>'
            + (f'<meta name="avature.portal.page" content="{page}"/>' if page
               else '<meta name="avature.portal.page" content/>')
            + body
        )

    def test_non_listing_portal_raises(self):
        # McKinsey: jobs.mckinsey.com is the "Careers Legacy" application
        # portal; it has no results container and no SearchJobs page, so
        # returning [] would hide that the board can't be fetched.
        page = self._portal_page(
            "Careers Legacy", "careerslegacy", "",
            '<a href="https://jobs.mckinsey.com/careerslegacy/Login">Log in</a>')
        with self.assertRaisesRegex(RuntimeError, "careerslegacy"):
            self.run_adapter(
                avature, avature.fetch_avature,
                {"name": "McKinsey", "url": "https://jobs.mckinsey.com"},
                [("GET", "jobs.mckinsey.com", jresp(text=page))])

    def test_empty_search_page_is_an_empty_board(self):
        # National Bank with no openings: the search page drops its results
        # container entirely, but still declares itself the SearchJobs page.
        page = self._portal_page(
            "Careers", "careers", "searchjobs",
            '<div class="section__content section__content--community"></div>')
        jobs, _ = self.run_adapter(
            avature, avature.fetch_avature,
            {"name": "Bank", "url": "https://careers.bank.com/en_CA/careers/searchjobs/"},
            [("GET", "careers.bank.com", jresp(text=page))])
        self.assertEqual(jobs, [])

    def test_empty_results_container_is_an_empty_board(self):
        # Lululemon/Xerox serve listings from the portal home page, whose
        # page meta is empty; with no openings only the results container
        # (and a placeholder article with no job link) is left.
        page = self._portal_page(
            "Careers", "careers", "",
            '<div class="section__content__results"><div class="results">'
            '<article class="article article--result"><h3>No results</h3>'
            '</article></div></div>')
        jobs, _ = self.run_adapter(
            avature, avature.fetch_avature,
            {"name": "Acme", "url": "https://careers.acme.com/en_US/careers"},
            [("GET", "careers.acme.com", jresp(text=page))])
        self.assertEqual(jobs, [])


class TestAvatureDescribe(MarkupDescribeCase, unittest.TestCase):
    """The job page has no JobPosting. It lays the posting out in `article--details`
    articles of fields: one whose fields are labelled is metadata (job id, worker type,
    even an unlabelled Locations line beside them), one with no label is the
    description (EA, Siemens, 2026-12-21)."""

    MODULE = avature
    BOARD = {"type": "avature", "url": "https://jobs.acme.com/en_US/careers/SearchJobs/"}
    JOB_URL = "https://jobs.acme.com/en_US/careers/JobDetail/Data-Intern/216811"

    @staticmethod
    def field(value, label=None, hidden=False):
        label = (f'<div class="article__content__view__field__label">{label}</div>'
                 if label else "")
        return (f'<div class="article__content__view__field{" visibility--hidden" if hidden else ""}">'
                f'{label}<div class="article__content__view__field__value">{value}</div></div>')

    def article(self, *fields, header=""):
        header = (f'<div class="article__header"><h3 class="article__header__text__title">'
                  f'{header}</h3></div>' if header else "")
        return (f'<article class="article article--details " >{header}'
                f'<div class="article__content"><div class="article__content__view">'
                f'{"".join(fields)}</div></div></article>')

    def page(self, description_article):
        return (self.article(self.field("<strong>Locations</strong>: Toronto, ON<br>"),
                             self.field("216811", "Role ID"), header="General Information")
                + description_article
                + self.article(self.field(" "), self.field("External careers site", "Post To",
                                                           hidden=True)))

    def test_description_article(self):
        text, calls = self.describe(self.page(self.article(
            self.field("\n  Acme makes things.\n  "), self.field(" "),
            self.field("<p>Build things &amp; ship.</p><div><div>Python</div></div>"),
            header="Description &amp; Requirements")))
        self.assertEqual(text, "Description & Requirements\n\nAcme makes things.\n\n"
                               "Build things & ship.\n\nPython")
        self.assertEqual(calls, [self.JOB_URL])

    def test_page_with_only_labelled_articles_is_blank(self):
        text, _ = self.describe(self.page(""))
        self.assertEqual(text, "")

    def test_labels_written_inline_lead_the_description(self):
        """lululemon's articles have no field markup: its metadata is "Label: value" text
        with no label to tell it by, so it comes first (2026-12-21)."""
        page = ('<article class="article article--details"><p><strong>Location</strong>: '
                'Taiwan</p></article><article class="article article--details">'
                '<h3 class="article__header__text__title">Description</h3><p>Build things.</p>'
                '</article>')
        text, _ = self.describe(page)
        self.assertEqual(text, "Location: Taiwan\n\nDescription\n\nBuild things.")


class TestAvatureShortfall(unittest.TestCase):
    """What an Avature portal reports about how much of it was read, through make_fetcher's
    fetch_board (#112). It declares no job total: paging follows each page's Next link,
    up to a fixed page limit (_PAGE_CAP)."""

    BOARD = {"name": "Acme", "type": "avature",
             "url": "https://jobs.acme.com/en_US/careers/SearchJobs/"}
    # A result the parser can't read: no title link.
    GARBLED = '<article class="article article--result"><p>Broken</p></article>'

    @staticmethod
    def article(n):
        return ('<article class="article article--result">'
                '<h3 class="article__header__text__title">'
                f'<a class="link" href="https://jobs.acme.com/en_US/careers/JobDetail/{n}">'
                f'Job {n}</a></h3><span class="list-item-location">Remote</span></article>')

    def _fetch(self, pages):
        """`pages` is a list of pages, each a list of job numbers (or HTML). Every page
        but the last links to the next."""
        def route(url, **kw):
            n = int(parse_qs(urlparse(url).query).get("jobOffset", ["0"])[0])
            rows = "".join(r if isinstance(r, str) else self.article(r) for r in pages[n])
            nxt = ('<li class="paginationNextLink"><a href="/en_US/careers/SearchJobs/'
                   f'?jobOffset={n + 1}">Next</a></li>' if n + 1 < len(pages) else "")
            return jresp(text=f'<div class="section__content__results">{rows}</div>{nxt}')
        return faults.fetch_offline(self.BOARD, [("GET", "jobs.acme.com", route)])

    def test_full_read_reports_nothing(self):
        result = self._fetch([[1, 2], [3]])
        self.assertEqual((len(result.jobs), result.error, result.shortfall), (3, None, None))

    def test_the_page_limit_with_a_next_page_left_is_reported(self):
        with mock.patch.object(avature, "_PAGE_CAP", 2):
            result = self._fetch([[1, 2], [3, 4], [5]])
        self.assertEqual(len(result.jobs), 4)
        self.assertEqual(result.shortfall, jobwatch.Shortfall(read=4, limit=True))

    def test_the_page_limit_on_the_last_page_is_not_a_gap(self):
        with mock.patch.object(avature, "_PAGE_CAP", 2):
            result = self._fetch([[1, 2], [3]])
        self.assertEqual((len(result.jobs), result.shortfall), (3, None))

    def test_a_posting_repeated_on_the_next_page_counts_once(self):
        result = self._fetch([[1, 2], [2, 3]])
        self.assertEqual((len(result.jobs), result.shortfall), (3, None))

    def test_unreadable_rows_count_as_received_and_are_reported_apart(self):
        result = self._fetch([[1, self.GARBLED], [2]])
        self.assertEqual((len(result.jobs), result.error), (2, None))
        self.assertEqual(result.shortfall, jobwatch.Shortfall(read=3, unreadable=1))
        self.assertFalse(result.shortfall.short)

    def test_unreadable_rows_and_the_page_limit_are_reported_together(self):
        with mock.patch.object(avature, "_PAGE_CAP", 1):
            result = self._fetch([[1, self.GARBLED], [2]])
        self.assertEqual(result.shortfall,
                         jobwatch.Shortfall(read=2, unreadable=1, limit=True))

    def test_results_that_are_all_unreadable_fail(self):
        result = self._fetch([[self.GARBLED, self.GARBLED]])
        self.assertEqual((result.jobs, result.error),
                         ([], "received 2 postings but could read none"))

    def test_an_empty_board_is_a_quiet_success(self):
        result = self._fetch([[]])
        self.assertEqual((result.jobs, result.error, result.shortfall), ([], None, None))

    def test_a_page_request_that_errors_fails_the_board(self):
        def route(url, **kw):
            if "jobOffset" in url:
                return jresp(status=503)
            return jresp(text=self.article(1) + '<li class="paginationNextLink">'
                              '<a href="/en_US/careers/SearchJobs/?jobOffset=1">Next</a></li>')
        result = faults.fetch_offline(self.BOARD, [("GET", "jobs.acme.com", route)])
        self.assertEqual(result.jobs, [])
        self.assertIn("503", result.error)


class TestJobvite(AdapterTestCase):
    """HTML-scraped Jobvite board at jobs.jobvite.com/<slug>."""

    PAGE = (
        '<table class="jv-job-list"><thead><tr>'
        '<th scope="col" class="jv-cws-sr-only">Job listing</th>'
        '<th scope="col" class="jv-cws-sr-only">Job location</th>'
        '</tr></thead><tbody>'
        '<tr>'
        '<td class="jv-job-list-name">'
        '<a href="/acme/job/oLwqAfw1">Software Intern &amp; Co-op</a>'
        '</td>'
        '<td class="jv-job-list-location">'
        '\n        \n            Toronto,\n            ON\n        \n'
        '</td>'
        '</tr>'
        '<tr>'
        '<td class="jv-job-list-name">'
        '<a href="/acme/job/oUvqAfw9">Data Analyst</a>'
        '</td>'
        '<td class="jv-job-list-location">'
        '\n        \n            Vancouver,\n            British Columbia\n        \n'
        '</td>'
        '</tr>'
        '</tbody></table>'
    )

    def test_normalizes(self):
        jobs, _ = self.run_adapter(
            jobvite, jobvite.fetch_jobvite,
            {"name": "Acme", "url": "https://jobs.jobvite.com/acme"},
            [("GET", "jobs.jobvite.com/acme", jresp(text=self.PAGE))])
        self.assert_contract(jobs)
        self.assertEqual(len(jobs), 2)
        j = jobs[0]
        self.assertEqual(j["id"], "jobvite:acme:oLwqAfw1")
        self.assertEqual(j["title"], "Software Intern & Co-op")
        self.assertEqual(j["location"], "Toronto, ON")
        self.assertEqual(j["posted"], "")
        self.assertEqual(j["url"],
                         "https://jobs.jobvite.com/acme/job/oLwqAfw1")
        self.assertEqual(j["company"], "Acme")
        self.assertEqual(jobs[1]["id"], "jobvite:acme:oUvqAfw9")
        self.assertEqual(jobs[1]["title"], "Data Analyst")
        self.assertEqual(jobs[1]["location"], "Vancouver, British Columbia")

    def test_empty_board(self):
        jobs, _ = self.run_adapter(
            jobvite, jobvite.fetch_jobvite,
            {"name": "Empty", "url": "https://jobs.jobvite.com/empty"},
            [("GET", "jobs.jobvite.com/empty",
              jresp(text='<div class="jv-wrapper">No jobs</div>'))])
        self.assertEqual(jobs, [])


class TestWorkable(AdapterTestCase):
    WIDGET_PAYLOAD = {
        "name": "Acme Corp",
        "jobs": [
            {
                "title": "  Software Intern  ",
                "shortcode": "ABC123DEF4",
                "city": "Toronto",
                "state": "Ontario",
                "country": "Canada",
                "published_on": "2026-07-01",
                "url": "https://apply.workable.com/j/ABC123DEF4",
                "shortlink": "https://apply.workable.com/j/ABC123DEF4",
            },
            {
                "title": "Data Analyst",
                "shortcode": "XYZ789GH01",
                "city": "Vancouver",
                "state": "British Columbia",
                "country": "Canada",
                "published_on": "2026-06-15",
                "url": "https://apply.workable.com/j/XYZ789GH01",
                "shortlink": "https://apply.workable.com/j/XYZ789GH01",
            },
        ],
    }

    def test_normalizes(self):
        jobs, _ = self.run_adapter(
            workable, workable.fetch_workable,
            {"name": "Acme", "url": "https://apply.workable.com/acme-corp"},
            [("GET", "apply.workable.com/api/v1/widget/accounts/acme-corp",
              jresp(payload=self.WIDGET_PAYLOAD))])
        self.assert_contract(jobs)
        self.assertEqual(len(jobs), 2)
        j = jobs[0]
        self.assertEqual(j["id"], "workable:acme-corp:ABC123DEF4")
        self.assertEqual(j["title"], "Software Intern")
        self.assertEqual(j["location"], "Toronto, Ontario, Canada")
        self.assertEqual(j["posted"], "2026-07-01")
        self.assertEqual(j["url"], "https://apply.workable.com/j/ABC123DEF4")
        self.assertEqual(j["company"], "Acme")

    def test_company_from_api(self):
        jobs, _ = self.run_adapter(
            workable, workable.fetch_workable,
            {"url": "https://apply.workable.com/acme-corp"},
            [("GET", "apply.workable.com/api/v1/widget/accounts/acme-corp",
              jresp(payload=self.WIDGET_PAYLOAD))])
        self.assert_contract(jobs)
        self.assertEqual(jobs[0]["company"], "Acme Corp")

    def test_empty_board(self):
        jobs, _ = self.run_adapter(
            workable, workable.fetch_workable,
            {"name": "Empty", "url": "https://apply.workable.com/empty"},
            [("GET", "apply.workable.com/api/v1/widget/accounts/empty",
              jresp(payload={"name": "Empty", "jobs": []}))])
        self.assertEqual(jobs, [])

    def test_missing_location_fields(self):
        payload = {"name": "X", "jobs": [{
            "title": "Remote Role", "shortcode": "REM001",
            "city": "", "state": "", "country": "",
            "published_on": "", "url": "https://apply.workable.com/j/REM001",
        }]}
        jobs, _ = self.run_adapter(
            workable, workable.fetch_workable,
            {"url": "https://apply.workable.com/x"},
            [("GET", "apply.workable.com/api/v1/widget/accounts/x",
              jresp(payload=payload))])
        self.assert_contract(jobs)
        self.assertEqual(jobs[0]["location"], "")
        self.assertEqual(jobs[0]["posted"], "")


class TestWorkableDescribe(ApiDescribeCase):
    """The description comes from the v2 per-job endpoint, in three HTML fields
    (DataVisor and Nuvei, 2026-12-20), the last two under headings named for them."""

    BOARD = {"url": "https://apply.workable.com/acme/"}
    API = "https://apply.workable.com/api/v2/accounts/acme/jobs/ABC123DEF4"

    def job(self, shortcode="ABC123DEF4"):
        listed = {"title": "Data Intern", "shortcode": shortcode, "city": "Toronto",
                  "url": "https://apply.workable.com/j/ABC123DEF4"}
        [job], _ = self.run_adapter(workable, workable.fetch_workable, self.BOARD, [
            ("GET", "api/v1/widget/accounts/acme", jresp(payload={"jobs": [listed]}))])
        return job

    def test_description_requirements_and_benefits(self):
        detail = {"shortcode": "ABC123DEF4", "description": "<p>Build things &amp; ship.</p>",
                  "requirements": "<ul><li>Python</li></ul>", "benefits": "<p>Snacks</p>"}
        text, fake = self.describe(workable, self.job(), self.BOARD,
                                   [("GET", self.API, jresp(payload=detail))])
        self.assertEqual(text, "Build things & ship.\n\nRequirements\n\n- Python"
                               "\n\nBenefits\n\nSnacks")
        self.assertEqual([c[1] for c in fake.calls], [self.API])

    def test_empty_part_leaves_out_its_heading(self):
        """Nuvei sends requirements and benefits as "": no heading over nothing."""
        detail = {"description": "<p>Build things.</p>", "requirements": "",
                  "benefits": None}
        text, _ = self.describe(workable, self.job(), self.BOARD,
                                [("GET", self.API, jresp(payload=detail))])
        self.assertEqual(text, "Build things.")

    def test_failing_response_raises(self):
        """A posting that is gone answers 404."""
        with self.assertRaises(RuntimeError):  # FakeResponse.raise_for_status
            self.describe(workable, self.job(), self.BOARD,
                          [("GET", self.API, jresp(status=404, text="Job not found"))])

    def test_posting_with_no_shortcode_is_blank_without_a_request(self):
        job = self.job(shortcode=None)
        self.assertEqual(job["id"], "workable:acme:Data Intern|Toronto")
        text, fake = self.describe(workable, job, self.BOARD, [])
        self.assertEqual((text, fake.calls), ("", []))


class TestZohoRecruit(AdapterTestCase):
    def _page_html(self, jobs_json, meta_json=None):
        import html as _html
        jobs_esc = _html.escape(json.dumps(jobs_json), quote=True)
        meta_esc = ""
        if meta_json is not None:
            meta_esc = '<input type="hidden" id="meta" value="' + _html.escape(json.dumps(meta_json), quote=True) + '">'
        return (
            '<html><body>'
            '<input type="hidden" id="jobs" value="' + jobs_esc + '">'
            + meta_esc +
            '</body></html>'
        )

    def test_normalizes(self):
        jobs_data = [
            {"id": "123456", "Posting_Title": "  ML Intern  ",
             "City": "Toronto", "State": "Ontario", "Country": "Canada",
             "Date_Opened": "2026-07-01", "Remote_Job": False},
            {"id": "789012", "Posting_Title": "Data Analyst",
             "City": "Vancouver", "State": "BC", "Country": "Canada",
             "Date_Opened": "2026-06-15", "Remote_Job": False},
        ]
        meta_data = {"org_info": {"company_name": "Acme Corp"}, "page_name": "Careers"}
        html_text = self._page_html(jobs_data, meta_data)
        jobs, _ = self.run_adapter(
            zohorecruit, zohorecruit.fetch_zohorecruit,
            {"url": "https://acme.zohorecruit.com/jobs/Careers"},
            [("GET", "acme.zohorecruit.com/jobs/Careers", jresp(text=html_text))])
        self.assert_contract(jobs)
        self.assertEqual(len(jobs), 2)
        j = jobs[0]
        self.assertEqual(j["id"], "zohorecruit:123456")
        self.assertEqual(j["title"], "ML Intern")
        self.assertEqual(j["location"], "Toronto, Ontario, Canada")
        self.assertEqual(j["posted"], "2026-07-01")
        self.assertIn("123456", j["url"])
        self.assertEqual(j["company"], "Acme Corp")

    def test_company_from_board_name(self):
        jobs_data = [{"id": "1", "Posting_Title": "Dev", "City": "", "State": "", "Country": ""}]
        html_text = self._page_html(jobs_data)
        jobs, _ = self.run_adapter(
            zohorecruit, zohorecruit.fetch_zohorecruit,
            {"name": "My Company", "url": "https://x.zohorecruit.com/jobs/Careers"},
            [("GET", "x.zohorecruit.com/jobs/Careers", jresp(text=html_text))])
        self.assert_contract(jobs)
        self.assertEqual(jobs[0]["company"], "My Company")

    def test_empty_board(self):
        html_text = self._page_html([])
        jobs, _ = self.run_adapter(
            zohorecruit, zohorecruit.fetch_zohorecruit,
            {"name": "Empty", "url": "https://empty.zohorecruit.com/jobs/Careers"},
            [("GET", "empty.zohorecruit.com/jobs/Careers", jresp(text=html_text))])
        self.assertEqual(jobs, [])

    def test_missing_fields(self):
        jobs_data = [{"id": "99", "Job_Opening_Name": "Remote Role",
                      "City": "", "State": "", "Country": ""}]
        meta_data = {"org_info": {"company_name": "X"}}
        html_text = self._page_html(jobs_data, meta_data)
        jobs, _ = self.run_adapter(
            zohorecruit, zohorecruit.fetch_zohorecruit,
            {"url": "https://x.zohorecruit.ca/jobs/Careers"},
            [("GET", "x.zohorecruit.ca/jobs/Careers", jresp(text=html_text))])
        self.assert_contract(jobs)
        self.assertEqual(jobs[0]["title"], "Remote Role")
        self.assertEqual(jobs[0]["location"], "")
        self.assertEqual(jobs[0]["posted"], "")

    def test_no_jobs_input_returns_empty(self):
        html_text = "<html><body>No jobs here</body></html>"
        jobs, _ = self.run_adapter(
            zohorecruit, zohorecruit.fetch_zohorecruit,
            {"name": "X", "url": "https://x.zohorecruit.com/jobs/Careers"},
            [("GET", "x.zohorecruit.com/jobs/Careers", jresp(text=html_text))])
        self.assertEqual(jobs, [])


class TestZohoRecruitDescribe(MarkupDescribeCase, unittest.TestCase):
    """The job page embeds its posting's record as `var jobs = JSON.parse('[...]')`, a
    JS string around JSON, with `Job_Description` on every tenant; the listing's jobs
    input has it only on some (Karbon Digital, not SquareShift, 2026-12-21)."""

    MODULE = zohorecruit
    BOARD = {"type": "zohorecruit", "url": "https://squareshift.zohorecruit.com/jobs/Careers"}
    JOB_URL = ("https://squareshift.zohorecruit.com/jobs/Careers/612657000010949001/"
               "Security-Engineer")
    # Trimmed from SquareShift's page: JSON's \" and \/ inside JS's \x22 and \\.
    RECORD = (r"{\x22Salary\x22:null,\x22Posting_Title\x22:\x22Security Engineer\x22,"
              r"\x22Job_Description\x22:\x22<span id=\\\x22spandesc\\\x22><p>Build things"
              r" \x26amp; ship.<\\\/p><ul><li>Python<\\\/li><\\\/ul><br\/><\\\/span>\x22,"
              r"\x22Date_Opened\x22:\x222026\-11\-13\x22,\x22id\x22:\x22612657000010949001\x22}")

    def job(self, url=None):
        return {**super().job(url), "id": "zohorecruit:612657000010949001"}

    @staticmethod
    def page(*records):
        return ("<script>var csrfParamName = \"crmcsrfparam\";\nvar CVRCust = {};\n"
                f"var jobs = JSON.parse('[{','.join(records)}]');\n"
                "var page_id  = '612657000000326267';</script>")

    def test_description_from_the_embedded_record(self):
        text, calls = self.describe(self.page(self.RECORD))
        self.assertEqual(text, "Build things & ship.\n\n- Python")
        self.assertEqual(calls, [self.JOB_URL])

    def test_record_is_picked_by_the_jobs_id(self):
        other = (r"{\x22Job_Description\x22:\x22<p>Not this<\\\/p>\x22,"
                 r"\x22id\x22:\x22612657000010940000\x22}")
        text, _ = self.describe(self.page(other, self.RECORD))
        self.assertEqual(text, "Build things & ship.\n\n- Python")

    def test_record_without_a_description_is_blank(self):
        text, _ = self.describe(self.page(
            r"{\x22Job_Description\x22:null,\x22id\x22:\x22612657000010949001\x22}"))
        self.assertEqual(text, "")

    def test_record_that_isnt_json_raises(self):
        with self.assertRaises(ValueError):
            self.describe(self.page(r"{id: 1}"))

    def test_closed_posting_is_blank(self):
        """An unknown job id gets a page with no jobs record (SquareShift, 2026-12-21)."""
        text, _ = self.describe("<script>var page_id  = '612657000000326267';</script>")
        self.assertEqual(text, "")


class TestJobviteDescribe(MarkupDescribeCase, unittest.TestCase):
    """The description is the job page's `jv-job-detail-description` div, on every
    tenant; only some (Ornge, not Nutanix, 2026-12-21) add a JobPosting."""

    MODULE = jobvite
    BOARD = {"type": "jobvite", "url": "https://jobs.jobvite.com/acme"}
    JOB_URL = "https://jobs.jobvite.com/acme/job/oFx8AfwE"
    PAGE = (
        '<style>.jv-job-detail-description ul {padding-left:20px}</style>'
        '<h2 class="jv-header">Data Intern</h2><p class="jv-job-detail-meta">Toronto, ON</p>'
        '<div class="jv-job-detail-top-actions"><a class="jv-button" href="/acme/job/x/apply">'
        'Apply</a></div>'
        '<div class="jv-job-detail-description" ng-non-bindable>\n<h3>Description</h3>'
        '<p ng-non-bindable><p>Build things &amp; ship.</p><div><ul><li>Python</li></ul>'
        '</div></p></div>'
        '<div class="jv-job-detail-bottom-actions"><a class="jv-button">Apply</a></div>')

    def test_description_div(self):
        text, calls = self.describe(self.PAGE)
        self.assertEqual(text, "Description\n\nBuild things & ship.\n\n- Python")
        self.assertEqual(calls, [self.JOB_URL])

    def test_closed_posting_is_blank(self):
        """An unknown posting redirects to the listing (?error=404), whose CSS still
        names the description class (Nutanix, 2026-12-21)."""
        text, _ = self.describe('<style>.jv-job-detail-description ul {padding:0}</style>'
                                '<table><tr><td class="jv-job-list-name">x</td></tr></table>')
        self.assertEqual(text, "")


class TestYello(AdapterTestCase):
    def run_adapter(self, module, fetch, board, rules, default=None):
        # Every job's detail page is fetched when title_ok isn't set; tests that
        # don't care about location get a page whose location span is empty.
        if default is None:
            default = self._detail_page("", "")
        return super().run_adapter(module, fetch, board, rules, default=default)

    def _search_html(self, jobs):
        items = []
        for slug, title, req_id, posted in jobs:
            items.append(
                f'<li class="search-results__item"><div class="clearfix">'
                f'<div class="search-results__jobinfo pull-left">'
                f'<a class="search-results__req_title" lang="en" '
                f'href="/jobs/{slug}?job_board_id=BOARD1">{title}</a>'
                f'<div><span>{req_id}</span></div></div>'
                f'<div class="search-results__post-time pull-right">{posted}</div>'
                f'</div></li>'
            )
        return "".join(items)

    def _search_resp(self, jobs, more=False):
        return jresp(payload={
            "html": self._search_html(jobs),
            "count_on_page": len(jobs),
            "more_requisitions": more,
            "display_count_text": f"{len(jobs)} Results",
        })

    def test_normalizes(self):
        jobs_data = [
            ("abc123", "Software Engineer", "100", "2d"),
            ("def456", "Data &amp; ML Intern", "200", "5d"),
        ]
        jobs, _ = self.run_adapter(
            yello, yello.fetch_yello,
            {"name": "Acme", "url": "https://acme.yello.co/job_boards/BOARD1"},
            [("GET", "acme.yello.co/job_boards/BOARD1/search",
              self._search_resp(jobs_data))])
        self.assert_contract(jobs)
        self.assertEqual(len(jobs), 2)
        j = jobs[0]
        self.assertEqual(j["id"], "yello:BOARD1:100")
        self.assertEqual(j["title"], "Software Engineer")
        self.assertEqual(j["posted"], "2d")
        self.assertEqual(j["url"],
                         "https://acme.yello.co/jobs/abc123?job_board_id=BOARD1")
        self.assertEqual(j["company"], "Acme")
        self.assertEqual(jobs[1]["title"], "Data & ML Intern")

    def test_pagination_stops(self):
        page1 = [("slug1", "Job A", "10", "1d")]
        page2 = [("slug2", "Job B", "20", "3d")]

        def route(url, **kw):
            pn = kw.get("params", {}).get("page_number", 1)
            if pn == 1:
                return self._search_resp(page1, more=True)
            return self._search_resp(page2, more=False)

        jobs, fake = self.run_adapter(
            yello, yello.fetch_yello,
            {"name": "X", "url": "https://x.yello.co/job_boards/B1"},
            [("GET", "x.yello.co/job_boards/B1/search", route)])
        self.assert_contract(jobs)
        self.assertEqual(len(jobs), 2)
        self.assertEqual(jobs[0]["id"], "yello:B1:10")
        self.assertEqual(jobs[1]["id"], "yello:B1:20")

    def test_empty_board(self):
        jobs, _ = self.run_adapter(
            yello, yello.fetch_yello,
            {"name": "Empty", "url": "https://empty.yello.co/job_boards/EMPTY"},
            [("GET", "empty.yello.co/job_boards/EMPTY/search",
              jresp(payload={"html": "", "count_on_page": 0,
                             "more_requisitions": False,
                             "display_count_text": "0 Results"}))])
        self.assertEqual(jobs, [])

    def test_company_falls_back_to_board_id(self):
        jobs_data = [("s1", "Dev", "1", "1d")]
        jobs, _ = self.run_adapter(
            yello, yello.fetch_yello,
            {"url": "https://co.yello.co/job_boards/MYBOARD"},
            [("GET", "co.yello.co/job_boards/MYBOARD/search",
              self._search_resp(jobs_data))])
        self.assert_contract(jobs)
        self.assertEqual(jobs[0]["company"], "MYBOARD")

    # The search fragment carries no location at all (EY Global, 2026-12): only
    # the job's own page names it, as a span after the req-id span.
    # The job page is content-negotiated: asked for JSON (as the search API is),
    # it answers `{}`, so only a request that accepts HTML sees the location.
    def _detail_page(self, req_id, location):
        page = ('<div class="details-top__title pull-left"><h1 lang="en">Role</h1>'
                f'<span>{req_id}</span><span>{location}</span></div>')

        def negotiate(url, **kw):
            accept = (kw.get("headers") or {}).get("Accept", "")
            return jresp(text="{}" if "json" in accept else page)
        return negotiate

    def test_location_read_from_detail_page(self):
        jobs, _ = self.run_adapter(
            yello, yello.fetch_yello,
            {"name": "Acme", "url": "https://acme.yello.co/job_boards/BOARD1"},
            [("GET", "acme.yello.co/job_boards/BOARD1/search",
              self._search_resp([("abc123", "Data Intern", "100", "NEW")])),
             ("GET", "acme.yello.co/jobs/abc123",
              self._detail_page("100", "CAN-Montr&#233;al"))])
        self.assert_contract(jobs)
        self.assertEqual(jobs[0]["location"], "CAN-Montréal")

    def test_detail_page_skipped_when_title_cannot_match(self):
        jobs, fake = self.run_adapter(
            yello, yello.fetch_yello,
            {"name": "Acme", "url": "https://acme.yello.co/job_boards/BOARD1",
             "title_ok": lambda t: "Intern" in t},
            [("GET", "acme.yello.co/job_boards/BOARD1/search",
              self._search_resp([("a1", "Data Intern", "1", "NEW"),
                                 ("b2", "Tax Manager", "2", "NEW")])),
             ("GET", "acme.yello.co/jobs/a1", self._detail_page("1", "SGP-Singapore"))])
        self.assertEqual([j["location"] for j in jobs], ["SGP-Singapore", ""])
        self.assertFalse(any("/jobs/b2" in url for _m, url, _kw in fake.calls))

    def test_failed_detail_page_keeps_job_blank(self):
        def refused(url, **kw):
            raise ConnectionError("refused")  # requests' errors are OSErrors

        jobs, _ = self.run_adapter(
            yello, yello.fetch_yello,
            {"name": "Acme", "url": "https://acme.yello.co/job_boards/BOARD1"},
            [("GET", "acme.yello.co/job_boards/BOARD1/search",
              self._search_resp([("a1", "Data Intern", "1", "NEW"),
                                 ("b2", "Cyber Intern", "2", "NEW")])),
             ("GET", "acme.yello.co/jobs/a1", refused),
             ("GET", "acme.yello.co/jobs/b2", jresp(status=500))])
        self.assert_contract(jobs)
        self.assertEqual([j["location"] for j in jobs], ["", ""])

    def test_empty_location_span_stays_blank(self):
        # EY leaves some jobs' location unset: the span is there but empty, and
        # the req id beside it must not be mistaken for a location.
        jobs, _ = self.run_adapter(
            yello, yello.fetch_yello,
            {"name": "Acme", "url": "https://acme.yello.co/job_boards/BOARD1"},
            [("GET", "acme.yello.co/job_boards/BOARD1/search",
              self._search_resp([("a1", "Data Intern", "1751907", "NEW")])),
             ("GET", "acme.yello.co/jobs/a1", self._detail_page("1751907", ""))])
        self.assertEqual(jobs[0]["location"], "")

    def test_multi_office_location_kept_whole(self):
        jobs, _ = self.run_adapter(
            yello, yello.fetch_yello,
            {"name": "Acme", "url": "https://acme.yello.co/job_boards/BOARD1"},
            [("GET", "acme.yello.co/job_boards/BOARD1/search",
              self._search_resp([("a1", "Data Intern", "1", "NEW")])),
             ("GET", "acme.yello.co/jobs/a1",
              self._detail_page("1", "IRL-Cork, IRL-Dublin, IRL-Galway"))])
        self.assertEqual(jobs[0]["location"], "IRL-Cork, IRL-Dublin, IRL-Galway")


class TestYelloDescribe(MarkupDescribeCase, unittest.TestCase):
    """The job page has no JobPosting; the description is its
    `job-details__description` section (EY Global, 2026-12-21), which nests <section>s
    and <div>s of its own."""

    MODULE = yello
    BOARD = {"type": "yello", "url": "https://acme.yello.co/job_boards/B1"}
    JOB_URL = "https://acme.yello.co/jobs/AZKv?job_board_id=B1"
    PAGE = (
        '<div class="details-top__title pull-left"><h1>Data Intern</h1>'
        '<div><span>123</span></div><span>CAN-Waterloo</span></div>'
        '<div class="job-details container-fluid"><section class="clearfix">'
        '<section class="job-details__description pull-left">'
        '<div class="inner clearfix ck-rendered-content"><h3>Overview</h3>'
        '<p><div><p>Build things &amp; ship.</p></div><div> </div></p><h3>You</h3>'
        '<p><div><ul style="list-style-type:disc"><li><p><span>Curious.</span></p></li>'
        '</ul></div></p></div></section>'
        '<aside class="job-details__sidebar pull-right"><div class="secondary-details__group">'
        '<span class="secondary-details__title">Country/Region</span>'
        '<span class="secondary-details__content">Egypt</span></div></aside></section></div>')

    def test_description_section(self):
        text, calls = self.describe(self.PAGE)
        self.assertEqual(text, "Overview\n\nBuild things & ship.\n\nYou\n\n- Curious.")
        self.assertEqual(calls, [self.JOB_URL])

    def test_closed_posting_is_blank(self):
        """An unknown posting redirects to the board's listing, which has no
        description section (EY Global, 2026-12-21)."""
        text, _ = self.describe('<div class="job-details container-fluid">'
                                '<a href="/jobs/x">Other job</a></div>')
        self.assertEqual(text, "")


class TestYelloShortfall(unittest.TestCase):
    """What a Yello board reports about how much of it was read, through make_fetcher's
    fetch_board (#112, #142). Page 1 declares the job total in words
    (`display_count_text`, "1812 Results"); later pages send -1 there. Each page says
    how many postings it holds (`count_on_page`) and whether more remain
    (`more_requisitions`). Paging stops at a fixed page limit (_PAGE_CAP)."""

    BOARD = {"name": "Acme", "type": "yello", "url": "https://acme.yello.co/job_boards/B1"}
    # A posting the fragment parser can't read: no title link.
    GARBLED = '<li class="search-results__item"><div>Broken</div></li>'

    @staticmethod
    def posting(n):
        return (f'<li><a class="search-results__req_title" href="/jobs/s{n}?job_board_id=B1">'
                f'Job {n}</a><div><span>{100 + n}</span></div></li>')

    def _fetch(self, pages, count_text=None):
        """`pages` is a list of (postings, more): job numbers (or HTML) and the page's
        more_requisitions flag. count_on_page counts every posting, readable or not. A
        page past the list is empty, with more_requisitions False; an int in place of a
        page is an HTTP status. `count_text` is page 1's display_count_text (left out
        when None); later pages send -1, as the live site does."""
        def search(url, **kw):
            n = kw["params"]["page_number"] - 1
            got = pages[n] if n < len(pages) else ([], False)
            if isinstance(got, int):
                return jresp(status=got)
            rows, more = got
            payload = {
                "html": "".join(r if isinstance(r, str) else self.posting(r) for r in rows),
                "count_on_page": len(rows), "more_requisitions": more}
            text = count_text if n == 0 else -1
            if text is not None:
                payload["display_count_text"] = text
            return jresp(payload=payload)
        return faults.fetch_offline(self.BOARD, [
            ("GET", "/job_boards/B1/search", search),
            ("GET", "/jobs/", jresp(text="<html>no location</html>"))])

    def test_full_read_reports_nothing(self):
        result = self._fetch([([1, 2], True), ([3], False)])
        self.assertEqual((len(result.jobs), result.error, result.shortfall), (3, None, None))

    def test_an_empty_page_while_more_remain_is_reported(self):
        result = self._fetch([([1, 2], True), ([], True)])
        self.assertEqual((len(result.jobs), result.error), (2, None))
        self.assertEqual(result.shortfall, jobwatch.Shortfall(read=2, stopped_at=2))

    def test_the_page_limit_with_more_left_is_reported(self):
        with mock.patch.object(yello, "_PAGE_CAP", 2):
            result = self._fetch([([1], True), ([2], True), ([3], False)])
        self.assertEqual(len(result.jobs), 2)
        self.assertEqual(result.shortfall, jobwatch.Shortfall(read=2, limit=True))

    def test_the_page_limit_on_the_last_page_is_not_a_gap(self):
        with mock.patch.object(yello, "_PAGE_CAP", 2):
            result = self._fetch([([1], True), ([2], False)])
        self.assertEqual((len(result.jobs), result.shortfall), (2, None))

    def test_a_posting_repeated_on_the_next_page_counts_once(self):
        """A posting added mid-read pushes page 1's last one onto page 2: 3 rows arrive,
        but they are 2 distinct postings, all of the board."""
        result = self._fetch([([1, 2], True), ([2], False)])
        self.assertEqual(result.shortfall, None)

    def test_unreadable_rows_count_as_received_and_are_reported_apart(self):
        result = self._fetch([([1, self.GARBLED], True), ([2], False)])
        self.assertEqual((len(result.jobs), result.error), (2, None))
        self.assertEqual(result.shortfall, jobwatch.Shortfall(read=3, unreadable=1))
        self.assertFalse(result.shortfall.short)

    def test_more_postings_said_to_remain_but_none_returned_fails(self):
        for pages in ([([], True)], [([self.GARBLED], True), ([], True)]):
            with self.subTest(pages=pages):
                result = self._fetch(pages)
                self.assertEqual((result.jobs, result.error),
                                 ([], "says more postings remain but returned none"))

    def test_an_empty_board_is_a_quiet_success(self):
        result = self._fetch([([], False)])
        self.assertEqual((result.jobs, result.error, result.shortfall), ([], None, None))

    def test_a_page_request_that_errors_fails_the_board(self):
        result = self._fetch([([1], True), 503])
        self.assertEqual(result.jobs, [])
        self.assertIn("503", result.error)

    def test_a_full_read_of_the_declared_total_reports_nothing(self):
        result = self._fetch([([1, 2], True), ([3], False)], count_text="3 Results")
        self.assertEqual((len(result.jobs), result.error, result.shortfall), (3, None, None))

    def test_fewer_distinct_postings_than_the_declared_total_is_reported(self):
        """EY Global (2026-12): rows repeat across pages as the ordering shifts, so the
        postings they push out never arrive. 3 rows, 2 distinct, of 3 declared."""
        result = self._fetch([([1, 2], True), ([2], False)], count_text="3 Results")
        self.assertEqual(len(result.jobs), 3)
        self.assertEqual(result.shortfall, jobwatch.Shortfall(read=2, total=3))
        self.assertEqual(jobwatch.gap_text(result.shortfall), "read 2 of 3")

    def test_a_total_with_a_thousands_separator_is_read(self):
        result = self._fetch([([1, 2], False)], count_text="1,812 Results")
        self.assertEqual(result.shortfall, jobwatch.Shortfall(read=2, total=1812))

    def test_a_missing_or_unreadable_total_is_unknown_and_does_not_fail(self):
        for count_text in (None, -1, "", "Results", [], "-1 Results"):
            with self.subTest(count_text=count_text):
                result = self._fetch([([1, 2], True), ([], True)], count_text=count_text)
                self.assertEqual((len(result.jobs), result.error), (2, None))
                self.assertEqual(result.shortfall, jobwatch.Shortfall(read=2, stopped_at=2))

    def test_a_declared_total_with_an_early_stop_reports_both(self):
        result = self._fetch([([1, 2], True), ([], True)], count_text="5 Results")
        self.assertEqual(result.shortfall, jobwatch.Shortfall(read=2, total=5, stopped_at=2))
        self.assertEqual(jobwatch.gap_text(result.shortfall),
                         "read 2 of 5, stopped at page 2 with more left")

    def test_a_declared_total_but_no_postings_fails(self):
        for more in (False, True):
            with self.subTest(more=more):
                result = self._fetch([([], more)], count_text="5 Results")
                self.assertEqual((result.jobs, result.error),
                                 ([], "declares 5 postings but returned none"))

    def test_an_empty_board_declaring_zero_is_a_quiet_success(self):
        result = self._fetch([([], False)], count_text="0 Results")
        self.assertEqual((result.jobs, result.error, result.shortfall), ([], None, None))


class TestADP(AdapterTestCase):
    """ADP Workforce Now staffing API: `locale` required, 1-based `$skip`,
    pages capped at 20 rows regardless of `$top`."""

    URL = ("https://workforcenow.adp.com/mascsr/default/mdf/recruitment/"
           "recruitment.html?cid=abc-123&ccId=19000101_000001&lang=en_CA"
           "&selectedMenuKey=CurrentOpenings")

    @staticmethod
    def _req(ext_id, title, locs, item="9200000000001_7"):
        fields = [{"nameCode": {"codeValue": "CareerCenterRefId"}}]
        if ext_id:
            fields.append({"nameCode": {"codeValue": "ExternalJobID"},
                           "stringValue": ext_id})
        return {"itemID": item, "requisitionTitle": title,
                "postDate": "2026-12-03T16:48:00",
                "customFieldGroup": {"stringFields": fields},
                "requisitionLocations": [
                    {"nameCode": {"shortName": s}} if s is not None else {"nameCode": {}}
                    for s in locs]}

    def _pages(self, url, **kw):
        if "$skip=1&" in url + "&":
            reqs = [self._req(str(600000 + i), f"Job {i}", [" Toronto, ON, CA"])
                    for i in range(20)]
        elif "$skip=21&" in url + "&":
            reqs = [self._req("618039", " Data Analyst ",
                              [" Remote, CA", None, " Toronto, ON, CA", " Remote, CA"])]
        else:
            raise AssertionError(f"unexpected page {url}")
        return jresp(payload={"jobRequisitions": reqs,
                              "meta": {"startSequence": 1, "totalNumber": 21}})

    def test_pages_one_based_and_stops_on_total(self):
        jobs, fake = self.run_adapter(
            adp, adp.fetch_adp, {"name": "Acme", "url": self.URL},
            [("GET", "job-requisitions", self._pages)])
        self.assert_contract(jobs)
        self.assertEqual(len(jobs), 21)
        self.assertEqual(len(fake.calls), 2)
        first = fake.calls[0][1]
        self.assertIn("locale=en_CA", first)
        self.assertIn("ccId=19000101_000001", first)
        self.assertIn("$top=20&$skip=1", first)  # literal `$`, not %24
        j = jobs[-1]
        self.assertEqual(j["id"], "adp:abc-123:618039")
        self.assertEqual(j["title"], "Data Analyst")
        self.assertEqual(j["location"], "Remote, CA ; Toronto, ON, CA")
        self.assertEqual(j["posted"], "2026-12-03")
        self.assertIn("jobId=618039", j["url"])
        self.assertIn("cid=abc-123", j["url"])
        self.assertNotIn("locale", j["url"])
        self.assertEqual(j["company"], "Acme")

    def test_empty_board(self):
        jobs, fake = self.run_adapter(
            adp, adp.fetch_adp, {"name": "Acme", "url": self.URL},
            [("GET", "job-requisitions", jresp(payload={
                "jobRequisitions": [], "meta": {"startSequence": 1, "totalNumber": 0}}))])
        self.assertEqual(jobs, [])
        self.assertEqual(len(fake.calls), 1)

    def test_item_id_fallback_and_pinned_fields(self):
        payload = {"jobRequisitions": [self._req("", "Dev", [], item="9201_3")],
                   "meta": {"totalNumber": 1}}
        jobs, fake = self.run_adapter(
            adp, adp.fetch_adp,
            {"name": "Acme", "url": "https://acme.com/careers", "cid": "pinned-cid"},
            [("GET", "job-requisitions", jresp(payload=payload))])
        self.assert_contract(jobs)
        self.assertEqual(jobs[0]["id"], "adp:pinned-cid:9201_3")
        self.assertEqual(jobs[0]["location"], "")
        self.assertIn("locale=en_US", fake.calls[0][1])  # lang default
        self.assertNotIn("ccId", fake.calls[0][1])

    def test_missing_cid_raises(self):
        with self.assertRaises(ValueError):
            self.run_adapter(adp, adp.fetch_adp,
                             {"url": "https://workforcenow.adp.com/x.html"}, [])


class TestADPDescribe(ApiDescribeCase):
    """The description comes from the requisition by key, `requisitionDescription`
    (Empire Life and VanderLande, 2026-12-20). The endpoint takes the ExternalJobID the
    job is keyed on as well as the itemID."""

    BOARD = {"name": "Acme", "url": TestADP.URL}
    QUERY = "?cid=abc-123&lang=en_CA&locale=en_CA&ccId=19000101_000001"
    API = ("https://workforcenow.adp.com/mascsr/default/careercenter/public/events/"
           "staffing/v1/job-requisitions")
    DETAIL = {"itemID": "9200000000001_7", "requisitionTitle": "Data Intern",
              "requisitionDescription": "<div><p>Ship &amp; learn.</p><ul><li>Python</li>"
                                        "</ul></div>"}

    def job(self, ext_id="618039", item="9200000000001_7"):
        req = TestADP._req(ext_id, "Data Intern", ["Toronto, ON, CA"], item=item)
        [job], _ = self.run_adapter(adp, adp.fetch_adp, self.BOARD, [
            ("GET", "job-requisitions", jresp(payload={"jobRequisitions": [req],
                                                       "meta": {"totalNumber": 1}}))])
        return job

    def test_description_from_the_requisition(self):
        text, fake = self.describe(adp, self.job(), self.BOARD,
                                   [("GET", "job-requisitions/", jresp(payload=self.DETAIL))])
        self.assertEqual(text, "Ship & learn.\n\n- Python")
        self.assertEqual([c[1] for c in fake.calls], [f"{self.API}/618039{self.QUERY}"])

    def test_job_keyed_on_its_item_id(self):
        job = self.job(ext_id=None)
        _, fake = self.describe(adp, job, self.BOARD,
                                [("GET", "job-requisitions/", jresp(payload=self.DETAIL))])
        self.assertEqual([c[1] for c in fake.calls],
                         [f"{self.API}/9200000000001_7{self.QUERY}"])

    def test_key_is_quoted_into_the_path(self):
        """ExternalJobID is set by the client: one with a "/" stays one path segment."""
        _, fake = self.describe(adp, self.job(ext_id="R&D/12"), self.BOARD,
                                [("GET", "job-requisitions/", jresp(payload=self.DETAIL))])
        self.assertEqual([c[1] for c in fake.calls], [f"{self.API}/R%26D%2F12{self.QUERY}"])

    def test_key_with_a_bar_is_still_asked_for(self):
        """A "|" alone doesn't mark a posting with no key: ExternalJobID is free text."""
        _, fake = self.describe(adp, self.job(ext_id="A|B"), self.BOARD,
                                [("GET", "job-requisitions/", jresp(payload=self.DETAIL))])
        self.assertEqual([c[1] for c in fake.calls], [f"{self.API}/A%7CB{self.QUERY}"])

    def test_empty_requisition_raises(self):
        """ADP answers an unknown key (or a request without `locale`) with 200 and an
        empty requisition, no itemID: not fetched, rather than a blank description."""
        shell = {"postingInstructions": [], "links": [], "organizationalUnits": [],
                 "requisitionLocations": [], "screeningRequirements": []}
        with self.assertRaises(LookupError):
            self.describe(adp, self.job(), self.BOARD,
                          [("GET", "job-requisitions/", jresp(payload=shell))])

    def test_failing_response_raises(self):
        with self.assertRaises(RuntimeError):  # FakeResponse.raise_for_status
            self.describe(adp, self.job(), self.BOARD,
                          [("GET", "job-requisitions/", jresp(status=500))])

    def test_posting_with_no_key_is_blank_without_a_request(self):
        job = self.job(ext_id=None, item=None)
        self.assertEqual(job["id"], "adp:abc-123:Data Intern|Toronto, ON, CA")
        text, fake = self.describe(adp, job, self.BOARD, [])
        self.assertEqual((text, fake.calls), ("", []))


class TestADPShortfall(unittest.TestCase):
    """What ADP reports about how much of a board it read, through make_fetcher's
    fetch_board: the jobs it got, and a shortfall only when the read came up short."""

    BOARD = {"name": "Acme", "type": "adp", "cid": "c1", "url": "https://acme.com/careers"}

    @staticmethod
    def _req(n):
        return {"itemID": f"item-{n}", "requisitionTitle": f"Job {n}",
                "customFieldGroup": {"stringFields": [
                    {"nameCode": {"codeValue": "ExternalJobID"}, "stringValue": str(n)}]}}

    def _fetch(self, pages, total):
        """`pages`: {1-based $skip: rows}. A $skip not listed gets an empty page."""
        def page(url, **kw):
            skip = int(url.rsplit("$skip=", 1)[1])
            return jresp(payload={"jobRequisitions": pages.get(skip, []),
                                  "meta": {"totalNumber": total}})
        return faults.fetch_offline(self.BOARD, [("GET", "job-requisitions", page)])

    def test_empty_later_pages_keep_the_jobs_and_report_the_gap(self):
        result = self._fetch({1: [self._req(i) for i in range(20)]}, total=39)
        self.assertIsNone(result.error)
        self.assertEqual(len(result.jobs), 20)
        self.assertEqual(result.shortfall, jobwatch.Shortfall(read=20, total=39))

    def test_full_read_reports_nothing(self):
        result = self._fetch({1: [self._req(i) for i in range(20)],
                              21: [self._req(20)]}, total=21)
        self.assertEqual((len(result.jobs), result.error, result.shortfall), (21, None, None))

    def test_a_posting_read_twice_counts_once(self):
        """A posting added mid-read pushes the last row of page 1 onto page 2, so page 2
        repeats it: 21 rows arrive, but only 20 distinct postings of the 21."""
        result = self._fetch({1: [self._req(i) for i in range(20)],
                              21: [self._req(19)]}, total=21)
        self.assertEqual(result.shortfall, jobwatch.Shortfall(read=20, total=21))

    def test_declared_postings_but_none_returned_fails(self):
        result = self._fetch({}, total=12)
        self.assertEqual(result.jobs, [])
        self.assertEqual(result.error, "declares 12 postings but returned none")

    def test_empty_board_without_a_total_is_a_quiet_success(self):
        result = self._fetch({}, total=None)
        self.assertEqual((result.jobs, result.error, result.shortfall), ([], None, None))

    def test_page_limit_with_pages_remaining_is_reported(self):
        pages = {1 + 20 * p: [self._req(20 * p + i) for i in range(20)] for p in range(3)}
        with mock.patch.object(adp, "_PAGE_CAP", 2):
            result = self._fetch(pages, total=60)
        self.assertEqual(len(result.jobs), 40)
        self.assertEqual(result.shortfall, jobwatch.Shortfall(read=40, total=60, limit=True))

    def test_page_limit_on_the_last_page_is_not_a_gap(self):
        pages = {1 + 20 * p: [self._req(20 * p + i) for i in range(20)] for p in range(2)}
        with mock.patch.object(adp, "_PAGE_CAP", 2):
            result = self._fetch(pages, total=40)
        self.assertEqual((len(result.jobs), result.shortfall), (40, None))

    def test_unreadable_row_is_reported_as_unreadable_not_as_a_missed_page(self):
        """21 rows of 23 arrived, 2 of them unreadable: 2 missed, 2 unreadable."""
        rows = [self._req(i) for i in range(19)] + ["not a posting", None]
        result = self._fetch({1: rows[:20], 21: rows[20:]}, total=23)
        self.assertIsNone(result.error)
        self.assertEqual(len(result.jobs), 19)
        self.assertEqual(result.shortfall, jobwatch.Shortfall(read=21, total=23, unreadable=2))

    def test_unreadable_rows_on_a_full_read_are_reported_but_not_short(self):
        """Unreadable rows count as received, so every declared row arriving is a full
        read, but the 2 lost jobs are still reported."""
        rows = [self._req(i) for i in range(19)] + ["not a posting", None]
        result = self._fetch({1: rows[:20], 21: rows[20:]}, total=21)
        self.assertEqual((len(result.jobs), result.error), (19, None))
        self.assertEqual(result.shortfall, jobwatch.Shortfall(read=21, total=21, unreadable=2))
        self.assertFalse(result.shortfall.short)

    def test_declared_postings_all_unreadable_fails(self):
        result = self._fetch({1: ["not a posting", 7]}, total=2)
        self.assertEqual(result.jobs, [])
        self.assertEqual(result.error, "declares 2 postings but returned none")


class PagedShortfallCases:
    """The shortfall cases every paged JSON adapter shares (#109), run through
    make_fetcher's fetch_board. A subclass says how its site pages: `BOARD`, `PAGE`
    (rows per page), `row(n)`, `index(url, **kw)` (the 0-based page a request asks
    for), `payload(rows, total)` (a page's response; a total of None leaves it out)
    and `routes(page)` (the rules, given the page handler).

    `pages` maps a page index to (rows, total), or to an HTTP status for a page that
    errors. A page not listed is empty and declares 0, as SmartRecruiters, UKG and
    Oracle do past the end."""

    def _fetch(self, pages):
        def page(url, **kw):
            got = pages.get(self.index(url, **kw), ([], 0))
            if isinstance(got, int):
                return jresp(status=got)
            return jresp(payload=self.payload(*got))
        return faults.fetch_offline(self.BOARD, self.routes(page))

    def rows(self, start, stop):
        return [self.row(n) for n in range(start, stop)]

    def test_empty_later_pages_keep_the_jobs_and_report_the_gap(self):
        P = self.PAGE
        for past_end in (0, P + 5):  # Dayforce keeps declaring the real total
            with self.subTest(past_end=past_end):
                result = self._fetch({0: (self.rows(0, P), P + 5), 1: ([], past_end)})
                self.assertIsNone(result.error)
                self.assertEqual(len(result.jobs), P)
                self.assertEqual(result.shortfall, jobwatch.Shortfall(read=P, total=P + 5))

    def test_full_read_reports_nothing(self):
        P = self.PAGE
        result = self._fetch({0: (self.rows(0, P), P + 1), 1: (self.rows(P, P + 1), P + 1)})
        self.assertEqual((len(result.jobs), result.error, result.shortfall), (P + 1, None, None))

    def test_a_posting_read_twice_counts_once(self):
        """A posting added mid-read pushes the last row of page 0 onto page 1."""
        P = self.PAGE
        result = self._fetch({0: (self.rows(0, P), P + 4), 1: ([self.row(P - 1)], P + 4)})
        self.assertEqual(result.shortfall, jobwatch.Shortfall(read=P, total=P + 4))

    def test_a_total_that_changes_is_compared_at_its_latest(self):
        P = self.PAGE
        grew = self._fetch({0: (self.rows(0, P), P + 1), 1: (self.rows(P, P + 1), P + 6)})
        self.assertEqual(grew.shortfall, jobwatch.Shortfall(read=P + 1, total=P + 6))
        shrank = self._fetch({0: (self.rows(0, P), P + 9), 1: (self.rows(P, P + 1), P + 1)})
        self.assertEqual((len(shrank.jobs), shrank.shortfall), (P + 1, None))

    def test_declared_postings_but_none_returned_fails(self):
        result = self._fetch({0: ([], 12)})
        self.assertEqual(result.jobs, [])
        self.assertEqual(result.error, "declares 12 postings but returned none")

    def test_empty_board_without_a_total_is_a_quiet_success(self):
        result = self._fetch({0: ([], None)})
        self.assertEqual((result.jobs, result.error, result.shortfall), ([], None, None))

    def test_a_page_request_that_errors_fails(self):
        P = self.PAGE
        result = self._fetch({0: (self.rows(0, P), P + 1), 1: 500})
        self.assertEqual((result.jobs, result.error), ([], "HTTP 500"))

    def test_unreadable_rows_count_as_received_and_are_reported_apart(self):
        """Of P + 1 rows received, 2 can't be read: a gap of 2 against P + 3, or none
        against P + 1, and the 2 unreadable rows are reported either way."""
        P = self.PAGE
        first = self.rows(0, P - 2) + ["not a posting", None]
        for total in (P + 3, P + 1):
            with self.subTest(total=total):
                result = self._fetch({0: (first, total), 1: (self.rows(P, P + 1), total)})
                self.assertIsNone(result.error)
                self.assertEqual(len(result.jobs), P - 1)
                self.assertEqual(result.shortfall,
                                 jobwatch.Shortfall(read=P + 1, total=total, unreadable=2))


class TestSmartRecruitersShortfall(PagedShortfallCases, unittest.TestCase):
    BOARD = {"name": "Acme", "type": "smartrecruiters",
             "url": "https://careers.smartrecruiters.com/Acme"}
    PAGE = 100

    @staticmethod
    def row(n):
        return {"id": f"p{n}", "name": f"Job {n}"}

    @staticmethod
    def index(url, params, **kw):
        return params["offset"] // 100

    @staticmethod
    def payload(rows, total):
        return {"content": rows, **({} if total is None else {"totalFound": total})}

    @staticmethod
    def routes(page):
        return [("GET", "api.smartrecruiters.com/v1/companies/Acme/postings", page)]


class TestUKGShortfall(PagedShortfallCases, unittest.TestCase):
    BOARD = {"name": "Acme", "type": "ukg",
             "url": "https://recruiting.ultipro.ca/ACME1000/JobBoard/abc-guid/"}
    PAGE = 100

    @staticmethod
    def row(n):
        return {"Id": f"guid-{n}", "Title": f"Job {n}"}

    @staticmethod
    def index(url, json, **kw):
        return json["opportunitySearch"]["Skip"] // 100

    @staticmethod
    def payload(rows, total):
        return {"opportunities": rows, **({} if total is None else {"totalCount": total})}

    @staticmethod
    def routes(page):
        return [("POST", "JobBoardView/LoadSearchResults", page)]


class TestOracleShortfall(PagedShortfallCases, unittest.TestCase):
    """Oracle reads page 0 first, then fans the pages its total calls for across its
    pool; the latest total is the one on the last page that had postings."""
    BOARD = {"name": "Acme", "type": "oracle",
             "url": "https://acme.fa.ca2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1"}
    PAGE = 200

    @staticmethod
    def row(n):
        return {"Id": f"{n}", "Title": f"Job {n}"}

    @staticmethod
    def index(url, params, **kw):
        return int(params["finder"].rsplit("offset=", 1)[1]) // 200

    @staticmethod
    def payload(rows, total):
        return {"items": [{"requisitionList": rows,
                           **({} if total is None else {"TotalJobsCount": total})}]}

    @staticmethod
    def routes(page):
        return [("GET", "acme.fa.ca2.oraclecloud.com/hcmRestApi", page)]


class TestDayforceShortfall(PagedShortfallCases, unittest.TestCase):
    BOARD = {"name": "Acme", "type": "dayforce",
             "url": "https://jobs.dayforcehcm.com/en-CA/acme/CANDIDATEPORTAL"}
    PAGE = 25

    @staticmethod
    def row(n):
        return {"jobPostingId": n, "jobTitle": f"Job {n}"}

    @staticmethod
    def index(url, json, **kw):
        """Dayforce pages on by rows received, so a start off a page boundary (after a
        short page) asks for rows no page holds."""
        return json["paginationStart"] / 25

    @staticmethod
    def payload(rows, total):
        return {"jobPostings": rows, **({} if total is None else {"maxCount": total})}

    @staticmethod
    def routes(page):
        return [("GET", "/api/auth/csrf", jresp(payload={"csrfToken": "t"})),
                ("POST", "/api/geo/acme/jobposting/search", page),
                ("GET", "jobs.dayforcehcm.com", jresp(text="<html>landing</html>"))]


class TestRippleMatchShortfall(unittest.TestCase):
    """RippleMatch pages until `has_next` is false, up to PAGE_CAP pages. Its live API
    no longer declares `total_items` (2026-12-19), so the page limit may be the only
    sign a board is short; a declared total is still compared when one comes."""

    BOARD = {"name": "Acme", "type": "ripplematch", "company": "Acme Corp",
             "url": "https://app.ripplematch.com/v2/public/company/acme"}

    @staticmethod
    def _row(n, company="Acme Corp"):
        return {"id": f"rm{n}", "companyName": company, "roleName": f"Job {n}"}

    def _fetch(self, pages):
        """`pages`: {1-based page: (rows, has_next, total_items or None)}, or an HTTP
        status for a page that errors. A page not listed is empty, with no next."""
        def page(url, params, **kw):
            got = pages.get(params["page"], ([], False, None))
            if isinstance(got, int):
                return jresp(status=got)
            rows, has_next, total = got
            pag = {"page": params["page"], "page_size": 3, "has_next": has_next,
                   **({} if total is None else {"total_items": total})}
            return jresp(payload={"jobs": rows, "pagination": pag})
        return faults.fetch_offline(
            self.BOARD, [("GET", "app.ripplematch.com/api/public/jobs/unified", page)])

    def rows(self, start, stop):
        return [self._row(n) for n in range(start, stop)]

    def test_full_read_without_a_total_reports_nothing(self):
        result = self._fetch({1: (self.rows(0, 3), True, None), 2: (self.rows(3, 4), False, None)})
        self.assertEqual((len(result.jobs), result.error, result.shortfall), (4, None, None))

    def test_page_limit_with_pages_remaining_is_reported(self):
        pages = {p: (self.rows(3 * p, 3 * p + 3), True, None) for p in (1, 2, 3)}
        with mock.patch.object(ripplematch, "PAGE_CAP", 2):
            result = self._fetch(pages)
        self.assertEqual(len(result.jobs), 6)
        self.assertEqual(result.shortfall, jobwatch.Shortfall(read=6, limit=True))

    def test_page_limit_on_the_last_page_is_not_a_gap(self):
        pages = {1: (self.rows(0, 3), True, None), 2: (self.rows(3, 6), False, None)}
        with mock.patch.object(ripplematch, "PAGE_CAP", 2):
            result = self._fetch(pages)
        self.assertEqual((len(result.jobs), result.shortfall), (6, None))

    def test_postings_of_other_companies_count_as_received(self):
        """The name search leaks other companies; dropping them is no gap."""
        others = [self._row(8, "Zed Inc"), self._row(9, "Other Co")]
        mixed = self._fetch({1: (others + self.rows(0, 1), False, 3)})
        self.assertEqual((len(mixed.jobs), mixed.error, mixed.shortfall), (1, None, None))
        only = self._fetch({1: (others, False, 2)})
        self.assertEqual((only.jobs, only.error, only.shortfall), ([], None, None))

    def test_a_minority_of_other_companies_with_pages_left_is_no_failure(self):
        """A narrowing search may leak other companies onto a page with more to come;
        as long as they aren't most of page 1, the board reads normally."""
        tie = [self._row(8, "Zed Inc")] + self.rows(0, 1)
        pages = {1: (tie, True, None), 2: ([self._row(9, "Zed Inc")] + self.rows(1, 3), False, None)}
        result = self._fetch(pages)
        self.assertEqual((len(result.jobs), result.error, result.shortfall), (3, None, None))

    def test_a_filter_that_does_not_narrow_fails_the_board(self):
        """No total comes any more: page 1 mostly of other companies, with pages left,
        means the API ignored the filter. That fails the board, not the page limit."""
        others = [self._row(n, f"Other {n}") for n in range(2)]
        result = self._fetch({p: (others + self.rows(p, p + 1), True, None) for p in (1, 2)})
        self.assertEqual((result.jobs, result.shortfall), ([], None))
        self.assertIn("company filter 'Acme Corp'", result.error)
        self.assertIn("isn't narrowing", result.error)

    def test_a_declared_total_with_empty_later_pages_is_a_gap(self):
        result = self._fetch({1: (self.rows(0, 3), True, 5), 2: ([], False, 0)})
        self.assertEqual(len(result.jobs), 3)
        self.assertEqual(result.shortfall, jobwatch.Shortfall(read=3, total=5))

    def test_a_total_that_changes_is_compared_at_its_latest(self):
        result = self._fetch({1: (self.rows(0, 3), True, 4), 2: (self.rows(3, 4), False, 6)})
        self.assertEqual(result.shortfall, jobwatch.Shortfall(read=4, total=6))

    def test_unreadable_rows_are_reported(self):
        result = self._fetch({1: (self.rows(0, 2) + ["not a posting", None], False, 4)})
        self.assertEqual(len(result.jobs), 2)
        self.assertEqual(result.shortfall, jobwatch.Shortfall(read=4, total=4, unreadable=2))

    def test_declared_postings_but_none_returned_fails(self):
        result = self._fetch({1: ([], False, 4)})
        self.assertEqual(result.error, "declares 4 postings but returned none")

    def test_a_page_request_that_errors_fails(self):
        result = self._fetch({1: (self.rows(0, 3), True, None), 2: 500})
        self.assertEqual((result.jobs, result.error), ([], "HTTP 500"))


class TestWorkdayShortfall(unittest.TestCase):
    """What Workday reports about how much of a board under the 2,000 cap it read,
    through make_fetcher's fetch_board. Page 0 declares the total; many tenants then
    declare `total: 0` on every later page while still sending rows (Motorola, HP,
    TC Energy; seen 2026-12-20), so only page 0's total is compared."""

    BOARD = {"name": "Acme", "type": "workday",
             "url": "https://acme.wd5.myworkdayjobs.com/en-US/Careers"}

    @staticmethod
    def row(n, req=None):
        return {"title": f"Job {n}", "externalPath": f"/job/Toronto/Job_R{n}",
                "bulletFields": [req or f"R{n}"], "locationsText": "Toronto",
                "postedOn": "Posted Today"}

    def rows(self, start, stop):
        return [self.row(n) for n in range(start, stop)]

    def _fetch(self, total, pages):
        """`pages` maps a page index to its rows, or to an HTTP status for a page that
        errors. A page not listed is empty. Later pages declare 0, as most tenants do."""
        def page(url, json, **kw):
            index = json["offset"] // 20
            got = pages.get(index, [])
            if isinstance(got, int):
                return jresp(status=got)
            return jresp(payload={"total": total if index == 0 else 0, "facets": [],
                                  "jobPostings": got})
        return faults.fetch_offline(self.BOARD, [("POST", "/wday/cxs/acme/Careers/jobs", page)])

    def test_empty_later_page_keeps_the_jobs_and_reports_the_gap(self):
        result = self._fetch(45, {0: self.rows(0, 20), 2: self.rows(40, 45)})
        self.assertIsNone(result.error)
        self.assertEqual(len(result.jobs), 25)
        self.assertEqual(result.shortfall, jobwatch.Shortfall(read=25, total=45))

    def test_full_read_reports_nothing(self):
        result = self._fetch(21, {0: self.rows(0, 20), 1: self.rows(20, 21)})
        self.assertEqual((len(result.jobs), result.error, result.shortfall), (21, None, None))

    def test_a_posting_read_twice_counts_once(self):
        """A posting added mid-read pushes the last row of page 0 onto page 1."""
        result = self._fetch(24, {0: self.rows(0, 20), 1: [self.row(19)]})
        self.assertEqual(result.shortfall, jobwatch.Shortfall(read=20, total=24))

    def test_two_postings_sharing_a_req_id_count_as_two(self):
        """Two postings of one requisition (two paths, one req id bullet) are two
        postings of the board, though they share a job id."""
        rows = self.rows(0, 19) + [self.row(19, req="R0")]
        result = self._fetch(20, {0: rows})
        self.assertEqual((result.error, result.shortfall), (None, None))

    def test_unreadable_rows_count_as_received_and_are_reported_apart(self):
        """Of 21 rows received, 2 can't be read: a gap of 2 against 23, or none
        against 21, and the 2 unreadable rows are reported either way."""
        first = self.rows(0, 18) + ["not a posting", None]
        for total in (23, 21):
            with self.subTest(total=total):
                result = self._fetch(total, {0: first, 1: self.rows(20, 21)})
                self.assertIsNone(result.error)
                self.assertEqual(len(result.jobs), 19)
                self.assertEqual(result.shortfall,
                                 jobwatch.Shortfall(read=21, total=total, unreadable=2))

    def test_declared_postings_but_none_returned_fails(self):
        result = self._fetch(12, {})
        self.assertEqual(result.jobs, [])
        self.assertEqual(result.error, "declares 12 postings but returned none")

    def test_a_page_request_that_errors_fails(self):
        result = self._fetch(21, {0: self.rows(0, 20), 1: 500})
        self.assertEqual((result.jobs, result.error), ([], "HTTP 500"))

    def test_a_later_page_without_a_job_list_fails(self):
        """Even past the end, Workday sends `jobPostings: []` (SOTI, 2026-12-20): a page
        without it is no job listing, not an empty page."""
        def page(url, json, **kw):
            if json["offset"]:
                return jresp(payload={"error": "something else"})
            return jresp(payload={"total": 21, "jobPostings": self.rows(0, 20)})
        result = faults.fetch_offline(self.BOARD,
                                      [("POST", "/wday/cxs/acme/Careers/jobs", page)])
        self.assertEqual(result.jobs, [])
        self.assertIn("jobPostings", result.error)


class TestTaleoEnterprise(AdapterTestCase):
    """Taleo Enterprise career sections, read through `jobsearch.ajax`: `!$!`-split
    segments, `!|!`-split fields, every job flattened into one run of fields whose
    columns each career section configures. Fixtures copy two live layouts."""

    URL = "https://arupjobs.taleo.net/careersection/ex/jobsearch.ftl?lang=en"

    @staticmethod
    def _tail(jid, title):
        return ["Apply", f"Apply for this position ({title})", jid, "true", "Re-apply",
                "Re-apply for this job", jid, "false", "false", jid, "false", "false",
                f"Submission for the position%5C: {title}", "false", "false",
                "Add to My Job Cart", f"Add this position to the job cart%5C: {title}",
                jid, "false", "false", "false"]

    @classmethod
    def _arup(cls, jid, title, location):
        """Arup's layout: location right after the id run, then job field, date, number."""
        return (["false", "false", jid, title, jid, title] + [jid] * 5
                + [location, "false", "", "", "", "", "Civil Engineering", "07-Dec-26",
                   "SHE0000HJ"] + cls._tail(jid, title))

    @classmethod
    def _hdr(cls, jid, title, location, more=""):
        """HDR's layout: a job-number column before location; `true` plus an overflow
        list when the job is posted in more places than the column shows."""
        group = ([location, "true", f"Position available in other locations%5C: {more}",
                  "More...", f"Position available in other locations%5C: {more}",
                  f", {more}"] if more else [location, "false", "", "", "", ""])
        return (["false", "false", "false", jid, title, jid, title] + [jid] * 5
                + ["193931"] + group + ["Full-time", "Jul 7, 2026"] + cls._tail(jid, title))

    @staticmethod
    def _ajax(records, total, size=2, page=1):
        meta = ["ftlerrors", "", "csrftoken", "abc=", "listRequisition.size", str(size),
                "listRequisition.nbElements", str(total), "rlPager.currentPage", str(page)]
        segs = ["ftlx1!|!ftlx_initTimeZoneAction_callback",
                "requisitionListInterface!|!validateTimeZoneId",
                "!|!".join(f for r in records for f in r),
                "!|!".join(meta), "topNavInterface!|!Welcome."]
        return jresp(text="!$!".join(segs))

    def _paged(self, pages, total, size=2):
        def route(url, data=None, **kw):
            page = int(data["rlPager.currentPage"])
            return self._ajax(pages[page - 1], total, size, page)
        return route

    def test_pages_arup_layout(self):
        pages = [[self._arup("362501", "Electrical Engineer (Building Services) ",
                             "United Kingdom-South Yorkshire-Sheffield"),
                  self._arup("354308", "Civil %26 Structural Engineer%5C: Bridges",
                             "Australia-Queensland-Brisbane")],
                 [self._arup("341988", "Senior Electrical Engineer",
                             "United Kingdom-Greater Manchester-Manchester")]]
        jobs, fake = self.run_adapter(
            taleo, taleo.fetch_taleo, {"name": "Arup", "url": self.URL},
            [("POST", "arupjobs.taleo.net/careersection/ex/jobsearch.ajax",
              self._paged(pages, total=3))])
        self.assert_contract(jobs)
        self.assertEqual([j["id"] for j in jobs],
                         ["taleo:arupjobs.taleo.net:362501", "taleo:arupjobs.taleo.net:354308",
                          "taleo:arupjobs.taleo.net:341988"])
        self.assertEqual(len(fake.calls), 2)
        j = jobs[1]
        self.assertEqual(j["title"], "Civil & Structural Engineer: Bridges")
        self.assertEqual(j["location"], "Australia-Queensland-Brisbane")
        self.assertEqual(j["url"], "https://arupjobs.taleo.net/careersection/ex/"
                                   "jobdetail.ftl?job=354308&lang=en")
        self.assertEqual(j["company"], "Arup")
        self.assertEqual(jobs[0]["title"], "Electrical Engineer (Building Services)")

    def test_hdr_layout_appends_other_locations(self):
        pages = [[self._hdr("786436", "ITS / Traffic Designer / EIT",
                            "United States-Virginia-Vienna",
                            more="United States-Virginia-Roanoke, United States-Maryland-Fulton"),
                  self._hdr("794630", "EVSE Design Manager", "United States-New Jersey-Newark")]]
        jobs, _ = self.run_adapter(
            taleo, taleo.fetch_taleo,
            {"url": "https://hdr.taleo.net/careersection/ex/jobsearch.ftl"},
            [("POST", "hdr.taleo.net/careersection/ex/jobsearch.ajax",
              self._paged(pages, total=2))])
        self.assert_contract(jobs)
        self.assertEqual(jobs[0]["location"],
                         "United States-Virginia-Vienna, United States-Virginia-Roanoke, "
                         "United States-Maryland-Fulton")
        self.assertEqual(jobs[1]["location"], "United States-New Jersey-Newark")
        self.assertEqual(jobs[1]["title"], "EVSE Design Manager")

    def test_resolves_section_from_tenant_redirect(self):
        # A vanity careers page names neither section nor tenant search page; the
        # tenant's section-less page redirects into its default section.
        moved = jresp(status=302, headers={
            "Location": "https://arupjobs.taleo.net:443/careersection/ex/mysubmissions.ftl"})
        pages = [[self._arup("362501", "Mechanical Engineer", "Hong Kong")]]
        jobs, fake = self.run_adapter(
            taleo, taleo.fetch_taleo,
            {"name": "Arup", "url": "https://jobs.arup.com", "host": "arupjobs.taleo.net"},
            [("GET", "arupjobs.taleo.net/careersection/mysubmissions.ftl", moved),
             ("POST", "arupjobs.taleo.net/careersection/ex/jobsearch.ajax",
              self._paged(pages, total=1))])
        self.assert_contract(jobs)
        self.assertEqual(jobs[0]["url"], "https://arupjobs.taleo.net/careersection/ex/"
                                         "jobdetail.ftl?job=362501&lang=en")
        self.assertIs(fake.calls[0][2].get("allow_redirects"), False)

    def test_empty_board(self):
        jobs, fake = self.run_adapter(taleo, taleo.fetch_taleo, {"url": self.URL},
                                      [("POST", "jobsearch.ajax", self._ajax([], total=0))])
        self.assertEqual(jobs, [])
        self.assertEqual(len(fake.calls), 1)

    def test_posted_date_from_either_layout(self):
        pages = [[self._arup("1", "A", "X"), self._hdr("2", "B", "Y")]]
        jobs, _ = self.run_adapter(taleo, taleo.fetch_taleo, {"url": self.URL},
                                   [("POST", "jobsearch.ajax", self._paged(pages, total=2))])
        self.assertEqual([j["posted"] for j in jobs], ["2026-12-07", "2026-07-07"])

    def test_layout_without_location_column_leaves_it_blank(self):
        # Without the location group, nothing else may pass for it: the record's
        # tail also has an id followed by a flag.
        rec = ["false", "false", "7", "A", "7", "A"] + ["7"] * 5 + ["Full-time"]
        rec += self._tail("7", "A")
        jobs, _ = self.run_adapter(taleo, taleo.fetch_taleo, {"url": self.URL},
                                   [("POST", "jobsearch.ajax", self._paged([[rec]], total=1))])
        self.assertEqual(jobs[0]["location"], "")


class TestTaleoEnterpriseDescribe(MarkupDescribeCase, unittest.TestCase):
    """An Enterprise job page (jobdetail.ftl) has no JobPosting. It carries the posting
    in its `initialHistory` field, in the encoding jobsearch.ajax answers in, with the
    segments' `!$!` written `!%24!` (HDR, 2026-12-21). The description is the posting
    record's rich-text fields (`!*!`); a tenant can instead send its job pages to a site
    of its own (Arup, to jobs.arup.com)."""

    MODULE = taleo
    BOARD = {"type": "taleo", "url": "https://acme.taleo.net/careersection/ex/jobsearch.ftl"}
    JOB_URL = "https://acme.taleo.net/careersection/ex/jobdetail.ftl?job=786436&lang=en"
    # The record segment, then the metadata naming it, then the page's callouts: the
    # equal-opportunity one is rich text too, but not the posting's. The benefits field
    # is plain text, which can't be told from the other columns.
    HISTORY = (
        "ftlx0!|!ftlUtil_resetPage!%24!requisitionDescriptionInterface!|!descRequisition"
        "!|!rdPager!%24!786436!|!true!|!786436!|!false!|!Submission for the position%5C: "
        "Data Intern - (Job Number%5C: 193931)!|!false!|!Data Intern!|!193931"
        "!|!!*!%3Cp%3EBuild things%5C: ship %26amp; learn.%3C/p%3E"
        "!|!!*!%3Cdiv%3E%3Cb%3ERequired Qualifications%3C/b%3E%3C/div%3E"
        "%3Cul%3E%3Cli%3EPython%3C/li%3E%3C/ul%3E"
        "!|!We provide benefits.!|!!|!Canada-Ontario-Toronto!|!Jul 7, 2026!|!true"
        "!%24!ftlerrors!|!!|!descRequisition.size!|!1!|!descRequisition.nbElements!|!1"
        "!|!sortby!|!11!%24!requisitionDescriptionInterface!|!!|!BusinessClass"
        "!|!!*!%3Cp%3EEqual opportunity.%3C/p%3E!|!Apply for this position online")

    def page(self, history):
        return ('<form name="ftlform" id="ftlform" method="post" action="jobdetail.ftl">'
                '<input type="hidden" name="initialHistory" id="initialHistory" '
                f'value="{history}" /></form>')

    def test_posting_record_rich_text(self):
        text, calls = self.describe(self.page(self.HISTORY))
        self.assertEqual(text, "Build things: ship & learn.\n\nRequired Qualifications"
                               "\n\n- Python")
        self.assertEqual(calls, [self.JOB_URL])

    def test_record_without_rich_text_is_blank(self):
        history = self.HISTORY.replace("!|!!*!%3Cp%3EBuild", "!|!%3Cp%3EBuild").replace(
            "!|!!*!%3Cdiv%3E", "!|!%3Cdiv%3E")
        text, _ = self.describe(self.page(history))
        self.assertEqual(text, "")

    def test_data_value_attribute_is_not_the_value(self):
        page = self.page(self.HISTORY).replace(' value="', ' data-value="x" value="')
        text, _ = self.describe(page)
        self.assertTrue(text.startswith("Build things"))

    def test_unknown_posting_is_blank(self):
        """An unknown job number gets a page with no posting on it (HDR, 2026-12-21)."""
        text, _ = self.describe('<form id="ftlform"><input type="hidden" name="lang" '
                                'id="lang" value="en" /></form><p>Job not found</p>')
        self.assertEqual(text, "")

    def test_tenants_own_site(self):
        """Arup's jobdetail.ftl redirects to its own site, which marks the description
        with a `job_description` div (2026-12-21)."""
        page = ('<div class="job_details"><h1>Data Intern</h1>'
                '<input type="hidden" class="jUserRefreshJobId" value="37793">'
                '<div class="job_description">\n<p><strong>Joining Acme</strong></p>'
                '<p>Build things.</p><p>&nbsp;<iframe src="https://example.com/v"></iframe></p>'
                '</div><div class="capsule_content similar_jobs"><a>Other job</a></div></div>')
        text, _ = self.describe(page)
        self.assertEqual(text, "Joining Acme\n\nBuild things.")

    def test_tenants_own_site_with_a_job_posting(self):
        text, _ = self.describe(job_posting_page("<p>From the JobPosting.</p>")
                                + '<div class="job_description"><p>Markup.</p></div>')
        self.assertEqual(text, "From the JobPosting.")


class TestTaleoEnterpriseShortfall(unittest.TestCase):
    """What an Enterprise career section reports about how much of it was read,
    through make_fetcher's fetch_board (#111). A job is only found by the id run it
    opens with, so there is no row this path could see and not read: it never
    reports unreadable rows."""

    BOARD = {"name": "Arup", "type": "taleo", "url": TestTaleoEnterprise.URL}

    def _fetch(self, pages):
        """`pages` maps a 1-based page to (job numbers, total), or to an HTTP status.
        A page not listed is empty and declares 0."""
        def page(url, data=None, **kw):
            number = int(data["rlPager.currentPage"])
            got = pages.get(number, ([], 0))
            if isinstance(got, int):
                return jresp(status=got)
            ids, total = got
            records = [TestTaleoEnterprise._arup(str(i), f"Job {i}", "Canada-Ontario-Toronto")
                       for i in ids]
            return TestTaleoEnterprise._ajax(records, total, page=number)
        return faults.fetch_offline(self.BOARD, [("POST", "jobsearch.ajax", page)])

    def test_empty_later_pages_keep_the_jobs_and_report_the_gap(self):
        for past_end in (0, 5):
            with self.subTest(past_end=past_end):
                result = self._fetch({1: ([1, 2], 5), 2: ([], past_end)})
                self.assertIsNone(result.error)
                self.assertEqual(len(result.jobs), 2)
                self.assertEqual(result.shortfall, jobwatch.Shortfall(read=2, total=5))

    def test_full_read_reports_nothing(self):
        result = self._fetch({1: ([1, 2], 3), 2: ([3], 3)})
        self.assertEqual((len(result.jobs), result.error, result.shortfall), (3, None, None))

    def test_a_posting_read_twice_counts_once(self):
        """Page 2 repeats a page-1 job, so only 3 of the 4 declared jobs arrive."""
        result = self._fetch({1: ([1, 2], 4), 2: ([2, 3], 4)})
        self.assertEqual((len(result.jobs), result.error), (3, None))
        self.assertEqual(result.shortfall, jobwatch.Shortfall(read=3, total=4))

    def test_a_total_that_grows_is_compared_at_its_latest(self):
        result = self._fetch({1: ([1, 2], 3), 2: ([3], 6)})
        self.assertEqual(result.shortfall, jobwatch.Shortfall(read=3, total=6))

    def test_declared_postings_but_none_returned_fails(self):
        result = self._fetch({1: ([], 12)})
        self.assertEqual(result.jobs, [])
        self.assertEqual(result.error, "declares 12 postings but returned none")

    def test_a_page_request_that_errors_fails(self):
        result = self._fetch({1: ([1, 2], 3), 2: 500})
        self.assertEqual((result.jobs, result.error), ([], "HTTP 500"))

    def test_a_page_that_is_not_a_job_list_fails(self):
        result = faults.fetch_offline(self.BOARD, [("POST", "jobsearch.ajax",
                                                    jresp(text="<html>sign in</html>"))])
        self.assertEqual(result.jobs, [])
        self.assertIn("page 1 has no job list", result.error)


class TestTaleoBusinessEdition(AdapterTestCase):
    """Taleo Business Edition (*.tbe.taleo.net): a shared pod serving many orgs. The
    search POST opens a session; later pages are HTML fragments behind the `next`
    link the server writes into each page. Fixtures copy Canadian Nuclear
    Laboratories' live markup."""

    URL = ("https://tre.tbe.taleo.net/tre01/ats/careers/v2/jobSearch"
           "?act=redirectCwsV2&cws=42&org=CNLLTD")
    BASE = "https://tre.tbe.taleo.net/tre01/ats/careers/v2"
    COLUMNS = ("Job Title", "Location", "Classification", "Refreshed Posting Date")

    @classmethod
    def _row(cls, rid, title, *cells):
        info = "".join(f'<div tabindex="0" >{c}</div>\n' for c in cells)
        return ('<div class="oracletaleocwsv2-accordion oracletaleocwsv2-accordion-expandable">'
                '<div class="oracletaleocwsv2-accordion-head-info">\n'
                f'<h4 class="oracletaleocwsv2-head-title"><a href="{cls.BASE}/viewRequisition'
                f'?org=CNLLTD&cws=42&rid={rid}" class="viewJobLink">{title}</a></h4>\n'
                f'{info}</div>\n<!--/.accordion-head-info -->\n'
                f'<a href="{cls.BASE}/applyRequisition?org=CNLLTD&cws=42&rid={rid}">Apply</a>'
                '</div>\n')

    @staticmethod
    def _next(row_from):
        return (f'<a href="/tre01/ats/careers/v2/searchResults?next&rowFrom={row_from}'
                '&act=null&sortColumn=null&sortOrder=null&currentTime=1" '
                'class="jscroll-next">next</a>')

    @classmethod
    def _first(cls, rows, total, nxt="", columns=COLUMNS, date_format="dd/mm/yy"):
        """The search POST's answer: total callout (left out when `total` is None), then
        the results container with the sort picker and rows, then the datepicker."""
        options = "".join(f'<option value="{cls.BASE}/searchResults?org=CNLLTD&cws=42'
                          f'&act=sort&sortColumn={i}">{c}</option>\n'
                          for i, c in enumerate(columns))
        picker = ('<select class="form-select orderbyPicker" id="sel1" name="sel1">\n'
                  f'{options}</select>')
        datepicker = (f"<script>$(function(){{$('#d').datepicker({{closeText:'Close',"
                      f"dateFormat:'{date_format}',firstDay:0}});}});</script>"
                      if date_format else "")
        callout = ("" if total is None else
                   '<div class="panel panel-default oracletaleocwsv2-totals-callout">'
                   f'<span class="oracletaleocwsv2-panel-number" tabindex="0">{total}</span></div>')
        return jresp(text=(
            f'{callout}<div class="oracletaleocwsv2-accordion-group oracletaleocwsv2-has-footer">'
            f'{picker}<div class="scroll">{"".join(rows)}{nxt}</div></div>{datepicker}'))

    @staticmethod
    def _fragment(rows, nxt=""):
        return jresp(text='<link rel="stylesheet" href="x.css"/>' + "".join(rows) + nxt)

    def test_pages_through_the_next_link(self):
        first = self._first([self._row("9244", "Biology Student", "Chalk River, ON",
                                       "Term", "14/12/2026"),
                             self._row("9278", "Communications &amp; Engagement Student",
                                       "Whiteshell Laboratories (Manitoba)", "Term",
                                       "14/09/2026")],
                            total=3, nxt=self._next(2))
        rest = self._fragment([self._row("9237", "Civil Engineering Student",
                                         "Fredericton", "Term", "01/12/2026")])
        jobs, fake = self.run_adapter(
            taleo, taleo.fetch_taleo,
            {"name": "Canadian Nuclear Laboratories", "url": self.URL},
            [("POST", "tre.tbe.taleo.net/tre01/ats/careers/v2/searchResults?org=CNLLTD&cws=42",
              first),
             ("GET", "tre.tbe.taleo.net/tre01/ats/careers/v2/searchResults?next&rowFrom=2",
              rest)])
        self.assert_contract(jobs)
        # The pod serves many orgs, so the org is part of the id.
        self.assertEqual([j["id"] for j in jobs],
                         ["taleo:tre.tbe.taleo.net:CNLLTD:9244",
                          "taleo:tre.tbe.taleo.net:CNLLTD:9278",
                          "taleo:tre.tbe.taleo.net:CNLLTD:9237"])
        self.assertEqual(fake.calls[0][2]["data"],
                         {"act": "search", "org": "CNLLTD", "cws": "42"})
        j = jobs[1]
        self.assertEqual(j["title"], "Communications & Engagement Student")
        self.assertEqual(j["url"], f"{self.BASE}/viewRequisition?org=CNLLTD&cws=42&rid=9278")
        self.assertEqual(j["company"], "Canadian Nuclear Laboratories")

    def _run(self, first, *fragments):
        rules = [("POST", "searchResults?org=", first)]
        rules += [("GET", f"rowFrom={i + 1}&", frag) for i, frag in enumerate(fragments)]
        rules.append(("GET", "viewRequisition", jresp()))  # no JobPosting on a job's page
        return self.run_adapter(taleo, taleo.fetch_taleo, {"url": self.URL}, rules)

    def test_location_and_date_come_from_the_declared_columns(self):
        # Page 1's sort picker names the columns; fragment pages carry no picker.
        first = self._first([self._row("1", "A", "Chalk River, ON", "Term", "14/12/2026")],
                            total=2, nxt=self._next(1))
        rest = self._fragment([self._row("2", "B", "Fredericton", "Term", "01/12/2026")])
        jobs, _ = self._run(first, rest)
        self.assertEqual([(j["location"], j["posted"]) for j in jobs],
                         [("Chalk River, ON", "2026-12-14"), ("Fredericton", "2026-12-01")])

    def test_other_column_order_and_us_date_format(self):
        # Another site: location in third place, dates month first. 05/06 would read
        # as 5 June under the day-first format, so only the declared one is used.
        first = self._first([self._row("1", "A", "Full-time", "05/06/2026", "Boston, MA")],
                            total=1,
                            columns=("Title", "Type", "Posted Date", "Job Location"),
                            date_format="mm/dd/yy")
        jobs, _ = self._run(first)
        self.assertEqual((jobs[0]["location"], jobs[0]["posted"]), ("Boston, MA", "2026-05-06"))

    def test_undeclared_date_format_leaves_posted_blank(self):
        first = self._first([self._row("1", "A", "Chalk River, ON", "Term", "05/06/2026")],
                            total=1, date_format=None)
        jobs, _ = self._run(first)
        self.assertEqual((jobs[0]["location"], jobs[0]["posted"]), ("Chalk River, ON", ""))

    def test_cells_not_matching_the_columns_are_not_guessed(self):
        first = self._first([self._row("1", "A", "Term", "14/12/2026")], total=1)
        jobs, _ = self._run(first)
        self.assertEqual((jobs[0]["location"], jobs[0]["posted"]), ("", ""))

    def test_page_naming_no_columns_leaves_them_blank(self):
        first = self._first([self._row("1", "A", "Chalk River, ON", "14/12/2026")],
                            total=1, columns=())
        jobs, _ = self._run(first)
        self.assertEqual((jobs[0]["title"], jobs[0]["location"], jobs[0]["posted"]),
                         ("A", "", ""))

    def test_empty_board(self):
        jobs, fake = self._run(self._first([], total=0))
        self.assertEqual(jobs, [])
        self.assertEqual(len(fake.calls), 1)

    def test_old_jsp_url_reads_the_same_list(self):
        # Pre-v2 links (searchResults.jsp) name the same pod, org and cws.
        first = self._first([self._row("1", "A", "X", "Term", "14/12/2026")], total=1)
        jobs, fake = self.run_adapter(
            taleo, taleo.fetch_taleo,
            {"url": "https://tre.tbe.taleo.net/tre01/ats/careers/searchResults.jsp"
                    "?org=CNLLTD&cws=42"},
            [("POST", "tre.tbe.taleo.net/tre01/ats/careers/v2/searchResults?org=CNLLTD&cws=42",
              first)])
        self.assertEqual(jobs[0]["id"], "taleo:tre.tbe.taleo.net:CNLLTD:1")

    def test_url_without_cws_is_refused(self):
        # The server answers a search without `cws` with a redirect, not jobs.
        with self.assertRaisesRegex(ValueError, "cws"):
            self.run_adapter(taleo, taleo.fetch_taleo,
                             {"url": "https://tre.tbe.taleo.net/tre01/ats/careers/v2/"
                                     "jobSearch?org=CNLLTD"}, [])


class TestTaleoBusinessDescribe(MarkupDescribeCase, unittest.TestCase):
    """A Business Edition job page (viewRequisition) may have no JobPosting; the description
    is its `cwsJobDescription` div, not the summary beside it whose class also ends in
    `job-description` (CNL, 2026-12-21)."""

    MODULE = taleo
    BOARD = {"type": "taleo", "url": "https://tre.tbe.taleo.net/tre01/ats/careers/v2/"
                                     "jobSearch?act=redirectCwsV2&cws=42&org=ACME"}
    JOB_URL = ("https://tre.tbe.taleo.net/tre01/ats/careers/v2/viewRequisition"
               "?org=ACME&cws=42&rid=9244")
    PAGE = (
        '<div class="col-xs-12 col-sm-12 col-md-4">'
        '<div class="well oracletaleocwsv2-job-description" tabindex="0">'
        '<strong>\nData Intern\n</strong><div class="row"><span class="small">'
        'Position Number</span><strong>1372</strong></div></div>'
        '<a href="https://tre.tbe.taleo.net/apply" class="btn">Apply Now</a></div>'
        '<div class="col-xs-12 col-sm-12 col-md-8"><div name="cwsJobDescription" tabindex="0" '
        'class="col-xs-12 row"><div style="all: unset;"> <p><span>Build things &amp; ship.'
        '</span></p><hr /><ul><li>Python</li></ul> </div></div>'
        '<div class="oracletaleocwsv2-button-navigation oracletaleocwsv2-job-description '
        'clearfix"><a href="/back" class="btn">Back</a></div></div>')

    def test_description_div(self):
        text, calls = self.describe(self.PAGE)
        self.assertEqual(text, "Build things & ship.\n\n- Python")
        self.assertEqual(calls, [self.JOB_URL])

    def test_closed_posting_is_blank(self):
        """An unknown rid gets a page with no description (CNL, 2026-12-21)."""
        text, _ = self.describe('<div class="well oracletaleocwsv2-job-description">'
                                '<strong>Search</strong></div>')
        self.assertEqual(text, "")


class TestTaleoBusinessShortfall(unittest.TestCase):
    """What a Business Edition career website reports about how much of it was read,
    through make_fetcher's fetch_board (#111). Paging follows each page's next link
    until a page adds no new job; a board still short then keeps its jobs."""

    BE = TestTaleoBusinessEdition
    BOARD = {"name": "CNL", "type": "taleo", "url": TestTaleoBusinessEdition.URL}
    # A job link the row pattern can't read: no heading closes it.
    GARBLED = (f'<div><a href="{TestTaleoBusinessEdition.BASE}/viewRequisition?org=CNLLTD'
               '&cws=42&rid=77" class="viewJobLink">Broken</a></div>')
    # The jobs either side of a broken link, read in full (#137).
    NEIGHBOURS = [("taleo:tre.tbe.taleo.net:CNLLTD:1", "Job 1", "Chalk River, ON", "2026-12-14"),
                  ("taleo:tre.tbe.taleo.net:CNLLTD:3", "Job 3", "Chalk River, ON", "2026-12-14")]

    def rows(self, *ids):
        return [self.BE._row(str(i), f"Job {i}", "Chalk River, ON", "Term", "14/12/2026")
                for i in ids]

    def _fetch(self, first, *fragments):
        rules = [("POST", "searchResults?org=", first)]
        rules += [("GET", f"rowFrom={i + 1}&", frag) for i, frag in enumerate(fragments)]
        rules.append(("GET", "viewRequisition", jresp()))  # no JobPosting on a job's page
        return faults.fetch_offline(self.BOARD, rules)

    def test_an_empty_later_page_keeps_the_jobs_and_reports_the_gap(self):
        result = self._fetch(self.BE._first(self.rows(1, 2), total=5, nxt=self.BE._next(1)),
                             self.BE._fragment([]))
        self.assertIsNone(result.error)
        self.assertEqual(len(result.jobs), 2)
        self.assertEqual(result.shortfall, jobwatch.Shortfall(read=2, total=5))

    def test_a_page_of_repeats_ends_the_read_and_the_gap_is_reported(self):
        """The next page repeats a job already seen, so paging stops one short."""
        result = self._fetch(self.BE._first(self.rows(1, 2), total=3, nxt=self.BE._next(1)),
                             self.BE._fragment(self.rows(2), nxt=self.BE._next(2)))
        self.assertEqual((len(result.jobs), result.error), (2, None))
        self.assertEqual(result.shortfall, jobwatch.Shortfall(read=2, total=3))

    def test_full_read_reports_nothing(self):
        result = self._fetch(self.BE._first(self.rows(1, 2), total=3, nxt=self.BE._next(1)),
                             self.BE._fragment(self.rows(3)))
        self.assertEqual((len(result.jobs), result.error, result.shortfall), (3, None, None))

    def test_unreadable_rows_count_as_received_and_are_reported_apart(self):
        """Of 3 job links, 1 can't be read: a gap of 1 against 4, or none against 3,
        and 1 unreadable either way."""
        for total in (4, 3):
            with self.subTest(total=total):
                result = self._fetch(self.BE._first(self.rows(1, 2) + [self.GARBLED],
                                                    total=total))
                self.assertIsNone(result.error)
                self.assertEqual(len(result.jobs), 2)
                self.assertEqual(result.shortfall,
                                 jobwatch.Shortfall(read=3, total=total, unreadable=1))

    def assert_broken_link_costs_no_neighbour(self, rows):
        """Jobs 1 and 3 read in full around the unreadable link between them."""
        result = self._fetch(self.BE._first(rows, total=3))
        self.assertIsNone(result.error)
        self.assertEqual([(j["id"], j["title"], j["location"], j["posted"]) for j in result.jobs],
                         self.NEIGHBOURS)
        self.assertEqual(result.shortfall, jobwatch.Shortfall(read=3, total=3, unreadable=1))

    def test_a_job_link_in_another_heading_does_not_take_the_next_title(self):
        """Job 2's link closes with </h3>: its title must not run on to job 3's </h4>."""
        one, two, three = self.rows(1, 2, 3)
        two = two.replace("<h4", "<h3").replace("</h4>", "</h3>")
        self.assert_broken_link_costs_no_neighbour([one, two, three])

    def test_a_job_link_in_a_div_is_not_a_cell_of_the_row_before(self):
        """The broken link sits in a <div> straight after job 1's cells (inside job 1's
        head-info, the one place a <div> can follow them): job 1 keeps its columns."""
        one, three = self.rows(1, 3)
        one = one.replace("</div>\n<!--/.accordion", self.GARBLED + "</div>\n<!--/.accordion", 1)
        self.assert_broken_link_costs_no_neighbour([one, three])

    PLACED = ("Chalk River, ON", "2026-12-14")
    BADGE = '<div class="badge">New</div>\n'
    ICON = '<div class="icon-wrap"><div class="icon"></div></div>\n'

    def test_an_extra_div_is_not_a_column(self):
        """A badge or icon wrapper after, before or between the column cells (#139)."""
        one, two = self.rows(1, 2)
        first_cell, second_cell = '<div tabindex="0" >Chalk', '<div tabindex="0" >Term'
        for extra in (self.BADGE, self.ICON):
            for where, mark in (("after", "</div>\n<!--/.accordion"),
                                ("before", first_cell), ("between", second_cell)):
                with self.subTest(extra=extra, where=where):
                    result = self._fetch(self.BE._first(
                        [one.replace(mark, extra + mark, 1), two], total=2))
                    self.assertEqual([(j["location"], j["posted"]) for j in result.jobs],
                                     [self.PLACED, self.PLACED])
                    self.assertIsNone(result.shortfall)

    def test_a_cell_with_more_attributes_is_still_a_column(self):
        row = self.rows(1)[0].replace('<div tabindex="0" >Term', '<div class="x" tabindex="0">Term')
        for where, mark in (("after", "</div>\n<!--/.accordion"),
                            ("before", '<div tabindex="0" >Chalk')):
            with self.subTest(where=where):
                result = self._fetch(self.BE._first(
                    [row.replace(mark, self.BADGE + mark, 1)], total=1))
                self.assertEqual([(j["location"], j["posted"]) for j in result.jobs],
                                 [self.PLACED])
                self.assertIsNone(result.shortfall)

    def test_text_in_a_div_inside_a_cell_is_never_taken_as_the_value(self):
        """Nothing declares whether it is the location or date, or a badge (#139)."""
        one, two = self.rows(1, 2)
        location, posted = self.PLACED
        for name, old, new, read in (
                ("badge after the location", "ON</div>", f"ON{self.BADGE}</div>",
                 ("", posted)),
                ("two places", "Chalk River, ON</div>",
                 "<div>Chalk River</div>\n<div>Ottawa</div></div>", ("", posted)),
                ("badge alone in the location", "Chalk River, ON</div>",
                 f"{self.BADGE}</div>", ("", posted)),
                ("badge before the location", ">Chalk", f">{self.BADGE}Chalk", ("", posted)),
                ("badge two divs deep", "Chalk River, ON</div>",
                 f"<div>{self.BADGE}</div></div>", ("", posted)),
                ("badge div inside a span", "Chalk River, ON</div>",
                 f"<span>{self.BADGE}</span></div>", ("", posted)),
                ("upper-case badge", "ON</div>", 'ON<DIV class="badge">New</DIV></div>',
                 ("", posted)),
                ("wrapper around the location", "Chalk River, ON</div>",
                 "<div>Chalk River, ON</div></div>", ("", posted)),
                ("places split by an empty div", "River, ON</div>",
                 'River, ON<div class="sep"></div>Ottawa</div>', ("", posted)),
                ("badge alone in the date", "14/12/2026", self.BADGE, (location, "")),
                ("badge before the date", ">14/12/2026", f">{self.BADGE}14/12/2026",
                 (location, ""))):
            with self.subTest(name):
                result = self._fetch(self.BE._first([one.replace(old, new, 1), two], total=2))
                self.assertEqual([(j["location"], j["posted"]) for j in result.jobs],
                                 [read, self.PLACED])
                self.assertEqual(result.shortfall,
                                 jobwatch.Shortfall(read=2, total=2, unplaced=1))

    def test_inline_markup_in_a_cell_is_kept_apart_from_the_value(self):
        """A badge in a <span> must not run into the province, or a location filter
        misses the job (#179)."""
        badge = '<span class="badge">New</span>'
        for name, cell, location in (
                ("badge after", f"Chalk River, ON{badge}", "Chalk River, ON New"),
                ("badge before", f"{badge}Chalk River, ON", "New Chalk River, ON"),
                ("badge two tags deep", f"Chalk River, ON<b>{badge}</b>", "Chalk River, ON New"),
                ("places split by a line break", "Chalk River, ON<br>Ottawa, ON",
                 "Chalk River, ON Ottawa, ON")):
            with self.subTest(name):
                row = self.rows(1)[0].replace("Chalk River, ON", cell, 1)
                result = self._fetch(self.BE._first([row], total=1))
                self.assertEqual([(j["location"], j["posted"]) for j in result.jobs],
                                 [(location, self.PLACED[1])])
                self.assertIsNone(result.shortfall)

    def test_inline_markup_in_a_title_is_kept_apart_from_it(self):
        """A badge must not run into the title's last word, or a whole-word title filter
        misses the job (#187)."""
        badge = '<span class="badge">New</span>'
        for name, link_text, title in (
                ("badge after", f"Data Intern{badge}", "Data Intern New"),
                ("badge before", f"{badge}Data Intern", "New Data Intern"),
                ("badge two tags deep", f"Data Intern<b>{badge}</b>", "Data Intern New"),
                ("title split by a line break", "Data Intern<br>Summer", "Data Intern Summer")):
            with self.subTest(name):
                row = self.rows(1)[0].replace("Job 1", link_text, 1)
                result = self._fetch(self.BE._first([row], total=1))
                self.assertEqual([j["title"] for j in result.jobs], [title])
                self.assertIsNone(result.shortfall)

    def test_a_comment_or_wrap_point_inside_a_title_word_does_not_split_it(self):
        for markup in ("<wbr>", "<!-- c -->"):
            with self.subTest(markup):
                row = self.rows(1)[0].replace("Job 1", f"Intern{markup}ship", 1)
                result = self._fetch(self.BE._first([row], total=1))
                self.assertEqual([j["title"] for j in result.jobs], ["Internship"])

    def test_dates_of_a_site_declaring_no_format_are_not_reported(self):
        result = self._fetch(self.BE._first(self.rows(1), total=1, date_format=None))
        self.assertEqual([j["posted"] for j in result.jobs], [""])
        self.assertIsNone(result.shortfall)

    def test_a_date_cell_whose_text_is_not_a_date_is_reported(self):
        """Inline markup leaves a badge in the cell's text, which then doesn't parse
        (#187)."""
        one, two = self.rows(1, 2)
        badge = '<span class="badge">New</span>'
        for name, cell in (("badge after", f"14/12/2026{badge}"),
                           ("badge before", f"{badge}14/12/2026"),
                           ("badge alone", badge)):
            with self.subTest(name):
                result = self._fetch(self.BE._first(
                    [one.replace("14/12/2026", cell, 1), two], total=2))
                self.assertEqual([(j["location"], j["posted"]) for j in result.jobs],
                                 [(self.PLACED[0], ""), self.PLACED])
                self.assertEqual(result.shortfall,
                                 jobwatch.Shortfall(read=2, total=2, unplaced=1))

    def test_inline_markup_around_part_of_a_value_adds_no_space_at_punctuation(self):
        row = self.rows(1)[0]
        for name, old, new in (
                ("province in bold", "River, ON", "River<b>, ON</b>"),
                ("whole location in a span", "Chalk River, ON", "<span>Chalk River, ON</span>"),
                ("year in bold", "14/12/2026", "14/12/<b>2026</b>")):
            with self.subTest(name):
                result = self._fetch(self.BE._first([row.replace(old, new, 1)], total=1))
                self.assertEqual([(j["location"], j["posted"]) for j in result.jobs],
                                 [self.PLACED])

    def test_a_badge_alone_in_an_unmarked_location_cell_is_not_the_location(self):
        row = self.rows(1)[0].replace(' tabindex="0" ', ' class="cell"')
        result = self._fetch(self.BE._first(
            [row.replace("Chalk River, ON", self.BADGE, 1)], total=1))
        self.assertEqual([(j["location"], j["posted"]) for j in result.jobs],
                         [("", self.PLACED[1])])
        self.assertEqual(result.shortfall, jobwatch.Shortfall(read=1, total=1, unplaced=1))

    def test_a_div_tag_in_a_comment_is_not_markup(self):
        """A commented </div> would close the badge early, in the row's last cell."""
        row = self.rows(1)[0].replace('<div tabindex="0" >Term</div>\n', "").replace(
            '<div tabindex="0" >14/12/2026</div>\n', "")
        badge = '<div class="badge"><!-- <i></i></div> -->New</div>'
        result = self._fetch(self.BE._first(
            [row.replace("Chalk River, ON", badge, 1)], total=1, columns=("Title", "Location")))
        self.assertEqual([j["location"] for j in result.jobs], [""])
        self.assertEqual(result.shortfall, jobwatch.Shortfall(read=1, total=1, unplaced=1))

    def test_a_nested_div_without_text_or_in_a_column_not_read_keeps_the_row(self):
        row = self.rows(1)[0]
        for name, old, new in (
                ("empty icon in the location", "ON</div>", f"ON{self.ICON}</div>"),
                ("badge in a column not read", "Term</div>", f"Term{self.BADGE}</div>")):
            with self.subTest(name):
                result = self._fetch(self.BE._first([row.replace(old, new, 1)], total=1))
                self.assertEqual([(j["location"], j["posted"]) for j in result.jobs],
                                 [self.PLACED])
                self.assertIsNone(result.shortfall)

    def test_cells_without_the_usual_markup_are_still_read(self):
        rows = [r.replace(' tabindex="0" ', ' class="cell"') for r in self.rows(1)]
        result = self._fetch(self.BE._first(rows, total=1))
        self.assertEqual([(j["location"], j["posted"]) for j in result.jobs], [self.PLACED])

    def test_a_row_that_does_not_match_the_columns_is_kept_and_reported(self):
        # A column is missing and a badge takes its place: 3 divs, but only 2 cells.
        odd = self.rows(1)[0].replace('<div tabindex="0" >Term</div>\n', self.BADGE)
        result = self._fetch(self.BE._first([odd] + self.rows(2), total=2))
        self.assertIsNone(result.error)
        self.assertEqual([(j["location"], j["posted"]) for j in result.jobs],
                         [("", ""), self.PLACED])
        self.assertEqual(result.shortfall, jobwatch.Shortfall(read=2, total=2, unplaced=1))
        self.assertFalse(result.shortfall.short)

    def test_a_board_with_no_matching_row_keeps_its_jobs(self):
        first = self.BE._first(self.rows(1, 2), total=3, columns=("Title", "Location"),
                               nxt=self.BE._next(1))
        result = self._fetch(first, self.BE._fragment(self.rows(2, 3)))
        self.assertIsNone(result.error)
        self.assertEqual(len(result.jobs), 3)
        # Job 2 came twice and is counted once.
        self.assertEqual(result.shortfall, jobwatch.Shortfall(read=3, total=3, unplaced=3))

    def test_declared_postings_but_none_returned_fails(self):
        result = self._fetch(self.BE._first([], total=4))
        self.assertEqual(result.jobs, [])
        self.assertEqual(result.error, "declares 4 postings but returned none")

    def test_a_page_request_that_errors_fails(self):
        result = self._fetch(self.BE._first(self.rows(1, 2), total=3, nxt=self.BE._next(1)),
                             jresp(status=500))
        self.assertEqual((result.jobs, result.error), ([], "HTTP 500"))

    def test_a_results_page_without_a_total_fails(self):
        """Job links alone don't make a job list: nothing holds them as results."""
        result = self._fetch(jresp(text="".join(self.rows(1, 2))))
        self.assertEqual(result.jobs, [])
        self.assertIn("no job total", result.error)

    # A results page with no total callout anywhere (CATSA, #192).

    def test_without_a_total_paging_follows_the_next_links_to_the_end(self):
        result = self._fetch(self.BE._first(self.rows(1, 2), total=None, nxt=self.BE._next(1)),
                             self.BE._fragment(self.rows(3, 4), nxt=self.BE._next(2)),
                             self.BE._fragment(self.rows(5)))
        self.assertEqual((result.error, result.shortfall), (None, None))
        self.assertEqual([j["title"] for j in result.jobs], [f"Job {i}" for i in range(1, 6)])

    def test_without_a_total_rows_with_only_a_title_are_read(self):
        """CATSA's sort picker names the title alone, and its rows have no cells."""
        rows = [self.BE._row("2551", "Advisor"), self.BE._row("2558", "Officer")]
        result = self._fetch(self.BE._first(rows, total=None, columns=("Title",),
                                            date_format=None))
        self.assertEqual((result.error, result.shortfall), (None, None))
        self.assertEqual([(j["title"], j["location"], j["posted"]) for j in result.jobs],
                         [("Advisor", "", ""), ("Officer", "", "")])

    def test_without_a_total_a_next_page_with_no_new_job_is_reported(self):
        for name, page in (("empty", self.BE._fragment([])),
                           ("repeats", self.BE._fragment(self.rows(2))),
                           ("repeats, naming a next page",
                            self.BE._fragment(self.rows(2), nxt=self.BE._next(2)))):
            with self.subTest(name):
                result = self._fetch(
                    self.BE._first(self.rows(1, 2), total=None, nxt=self.BE._next(1)), page)
                self.assertIsNone(result.error)
                self.assertEqual([j["title"] for j in result.jobs], ["Job 1", "Job 2"])
                self.assertEqual(result.shortfall,
                                 jobwatch.Shortfall(read=2, total=None, stopped_at=2))
                self.assertTrue(result.shortfall.short)

    def test_without_a_total_a_first_page_with_no_job_but_a_next_link_fails(self):
        result = self._fetch(self.BE._first([], total=None, nxt=self.BE._next(1)))
        self.assertEqual(result.jobs, [])
        self.assertEqual(result.error, "says more postings remain but returned none")

    def test_without_a_total_an_empty_job_list_is_an_empty_board(self):
        """An empty results page keeps its container, and drops the sort picker."""
        result = self._fetch(jresp(text=(
            '<section><div class="oracletaleocwsv2-accordion-group oracletaleocwsv2-has-footer">'
            '\n</div><!--accordion-group has-footer --></section>')))
        self.assertEqual((result.jobs, result.error, result.shortfall), ([], None, None))

    def test_a_page_that_is_not_a_job_list_fails(self):
        """The search and login pages have no results container, though their styles name
        it, and other elements' classes start with its name."""
        result = self._fetch(jresp(text=(
            "<style>.oracletaleocwsv2-accordion-group.oracletaleocwsv2-has-footer:after {}</style>"
            '<div class="oracletaleocwsv2-accordion-group-head"></div><form></form>')))
        self.assertEqual(result.jobs, [])
        self.assertIn("not a job list", result.error)


class TestTaleoBusinessJobPage(unittest.TestCase):
    """A Business Edition job whose results row leaves out its location or posting date
    gets it from its own page's JobPosting. Shaped like CATSA's site (2026-12-29), whose
    rows carry only a title (#193)."""

    BE = TestTaleoBusinessEdition
    TITLE_ONLY = {"total": None, "columns": ("Title",), "date_format": None}
    FILLED = ("Ottawa - Head Office, Ontario, CA", "2026-12-29")

    @staticmethod
    def _page(posted="2026-12-29 00:00:00.0"):
        data = {"title": "Student", "datePosted": posted,
                "jobLocation": {"@type": "Place", "address": {
                    "@type": "PostalAddress", "addressLocality": "Ottawa - Head Office",
                    "addressRegion": "Ontario", "streetAddress": "99 Bank St., 13th Floor",
                    "addressCountry": {"@type": "Country", "name": "CA"}}},
                "@context": "http://schema.org", "@type": "JobPosting"}
        return jresp(text=f'<script type="application/ld+json">{json.dumps(data)}</script>')

    def _fetch(self, first, pages, title_ok=lambda title: True):
        """The board's jobs, what it reported, and the rids of the job pages it asked
        for. `pages` maps a rid to its job page."""
        reports = []
        board = {"url": self.BE.URL, "title_ok": title_ok,
                 "report_read": lambda **report: reports.append(report)}
        rules = [("POST", "searchResults?org=", first)]
        rules += [("GET", f"&rid={rid}", page) for rid, page in pages.items()]
        with fakehttp.offline(taleo, rules) as fake:
            jobs = taleo.fetch_taleo(board)
        asked = [url.rsplit("rid=", 1)[1] for method, url, _ in fake.calls if method == "GET"]
        return jobs, reports[0], asked

    @staticmethod
    def _values(jobs):
        return [(j["location"], j["posted"]) for j in jobs]

    def test_one_request_fills_both_values(self):
        """CATSA's own job pages write the date both ways."""
        for posted in ("2026-12-29 00:00:00.0", "Tue Dec 29 00:00:00 GMT 2026"):
            with self.subTest(posted):
                jobs, _, asked = self._fetch(
                    self.BE._first([self.BE._row("2556", "Student")], **self.TITLE_ONLY),
                    {"2556": self._page(posted)})
                self.assertEqual(self._values(jobs), [self.FILLED])
                self.assertEqual(asked, ["2556"])

    def test_a_value_from_the_row_is_kept(self):
        for name, cells, values in (
                ("location", ("Chalk River, ON", "Term", ""), ("Chalk River, ON", self.FILLED[1])),
                ("date", ("", "Term", "14/12/2026"), (self.FILLED[0], "2026-12-14"))):
            with self.subTest(name):
                jobs, _, _ = self._fetch(
                    self.BE._first([self.BE._row("1", "Student", *cells)], total=1),
                    {"1": self._page()})
                self.assertEqual(self._values(jobs), [values])

    def test_only_blank_jobs_that_could_match_are_looked_up(self):
        """Nor is a row whose link names no job: it has no page of its own."""
        rows = [self.BE._row("1", "Student", "Chalk River, ON", "Term", "14/12/2026"),
                self.BE._row("2", "Director", "", "Term", ""),
                self.BE._row("", "Student", "", "Term", ""),
                self.BE._row("4", "Student", "", "Term", "")]
        jobs, _, asked = self._fetch(self.BE._first(rows, total=4), {"4": self._page()},
                                     title_ok=lambda title: title == "Student")
        self.assertEqual(asked, ["4"])
        self.assertEqual(self._values(jobs), [("Chalk River, ON", "2026-12-14"), ("", ""),
                                              ("", ""), self.FILLED])

    def test_a_lookup_that_finds_nothing_leaves_the_job_blank(self):
        def unreachable(url, **kw):
            raise OSError("connection reset")

        no_date = (self.FILLED[0], "")
        for name, page, values in (
                ("error status", jresp(status=500), ("", "")),
                ("failed request", unreachable, ("", "")),
                ("no JobPosting", jresp(text="<html>Apply</html>"), ("", "")),
                ("a date in no known form", self._page("29/12/2026"), no_date),
                ("a date that isn't text", self._page(20261229), no_date)):
            with self.subTest(name):
                rows = [self.BE._row("1", "Student"), self.BE._row("2", "Student")]
                jobs, _, _ = self._fetch(self.BE._first(rows, **self.TITLE_ONLY),
                                         {"1": page, "2": self._page()})
                self.assertEqual(self._values(jobs), [values, self.FILLED])

    def test_a_misread_row_its_page_fills_is_not_reported(self):
        """Rows short of a cell: only the one whose page has no data is still unplaced."""
        rows = [self.BE._row("1", "Student", "Term"), self.BE._row("2", "Student", "Term")]
        jobs, report, _ = self._fetch(self.BE._first(rows, total=2),
                                      {"1": self._page(), "2": jresp()})
        self.assertEqual(self._values(jobs), [self.FILLED, ("", "")])
        self.assertEqual(report["unplaced"], 1)


class TestTeamtailor(AdapterTestCase):
    """Teamtailor career sites publish every open job as RSS at <origin>/jobs.rss,
    with locations in the feed's tt: namespace (shaped like careers.keepit.com)."""

    @staticmethod
    def _loc(name, city, country):
        return (f"<tt:location><tt:name>{name}</tt:name><tt:address></tt:address>"
                f"<tt:zip></tt:zip><tt:city>{city}</tt:city>"
                f"<tt:country>{country}</tt:country></tt:location>")

    @staticmethod
    def _item(title, link, guid, pub, locations="", remote="none"):
        return (f"<item><title>{title}</title><description>&lt;p&gt;x&lt;/p&gt;</description>"
                f"<pubDate>{pub}</pubDate><link>{link}</link>"
                f"<remoteStatus>{remote}</remoteStatus><guid>{guid}</guid>"
                f"<tt:locations>{locations}</tt:locations>"
                f"<tt:department>Sales</tt:department><tt:role></tt:role></item>")

    @staticmethod
    def _feed(items, title="Keepit"):
        return ('<?xml version="1.0" encoding="UTF-8"?>'
                '<rss version="2.0" xmlns:tt="https://teamtailor.com/locations"><channel>'
                f"<title>{title}</title><description>Open jobs</description>"
                f"<link>https://careers.keepit.com/jobs</link>{''.join(items)}"
                "</channel></rss>")

    def _run(self, feed, url="https://careers.keepit.com/jobs", **board):
        return self.run_adapter(
            teamtailor, teamtailor.fetch_teamtailor, {"url": url, **board},
            [("GET", "careers.keepit.com/jobs.rss", jresp(text=feed))])

    def test_normalizes_several_items(self):
        feed = self._feed([
            self._item("  Junior SDR  ",
                       "https://careers.keepit.com/jobs/8879726-junior-sdr",
                       "7db923f7-e2b2-431e-ba3b-83d9971e78a0",
                       "Mon, 14 Dec 2026 10:21:11 +0100",
                       self._loc("US, Dallas", "Dallas", "United States")),
            self._item("Ecosystem Development Manager",
                       "https://careers.keepit.com/jobs/8843393-ecosystem-development-manager",
                       "5f3ac8ef-5dd9-4364-8fd0-46a377dcadca",
                       "Fri, 04 Dec 2026 14:14:01 +0100",
                       self._loc("Germany, München", "München", "Germany")
                       + self._loc("Denmark, Copenhagen", "København", "Denmark"),
                       remote="fully"),
            self._item("Nurse Practitioner",
                       "https://careers.keepit.com/jobs/759012-nurse-practitioner",
                       "de1fa854-0ad8-46f6-a2af-7e5a618bea01",
                       "Mon, 14 Dec 2026 23:14:24 -0500",
                       self._loc("38 Major Street - Hospice", "Toronto", "Canada")),
        ])
        jobs, fake = self._run(feed)
        self.assert_contract(jobs)
        self.assertEqual(len(fake.calls), 1)
        self.assertEqual(
            [(j["id"], j["title"], j["location"], j["posted"]) for j in jobs],
            [("teamtailor:careers.keepit.com:7db923f7-e2b2-431e-ba3b-83d9971e78a0",
              "Junior SDR", "Dallas, United States", "2026-12-14"),
             ("teamtailor:careers.keepit.com:5f3ac8ef-5dd9-4364-8fd0-46a377dcadca",
              "Ecosystem Development Manager",
              "München, Germany; København, Denmark", "2026-12-04"),
             # The posting's own date, not the UTC one (15 Dec).
             ("teamtailor:careers.keepit.com:de1fa854-0ad8-46f6-a2af-7e5a618bea01",
              "Nurse Practitioner", "Toronto, Canada", "2026-12-14")])
        self.assertEqual(jobs[0]["url"],
                         "https://careers.keepit.com/jobs/8879726-junior-sdr")
        self.assertEqual({j["company"] for j in jobs}, {"Keepit"})

    def test_root_url_reads_the_same_feed(self):
        feed = self._feed([self._item("A", "https://careers.keepit.com/jobs/1-a", "g1",
                                      "Mon, 14 Dec 2026 10:21:11 +0100")])
        jobs, fake = self._run(feed, url="https://careers.keepit.com/", name="Keepit A/S")
        self.assertEqual(fake.calls[0][1], "https://careers.keepit.com/jobs.rss")
        self.assertEqual(jobs[0]["company"], "Keepit A/S")

    def test_location_without_city_or_country_uses_its_label(self):
        feed = self._feed([
            self._item("A", "https://careers.keepit.com/jobs/1-a", "g1",
                       "Mon, 14 Dec 2026 10:21:11 +0100",
                       self._loc("Head Office", "", "")),
            self._item("B", "https://careers.keepit.com/jobs/2-b", "g2",
                       "Mon, 14 Dec 2026 10:21:11 +0100"),
        ])
        jobs, _ = self._run(feed)
        self.assert_contract(jobs)
        self.assertEqual([j["location"] for j in jobs], ["Head Office", ""])

    def test_empty_feed(self):
        jobs, _ = self._run(self._feed([]))
        self.assertEqual(jobs, [])

    def test_item_without_guid_keys_on_the_link_job_id(self):
        # The link's title slug changes on a rename; its numeric job id doesn't.
        feed = self._feed([
            self._item("A", "https://careers.keepit.com/jobs/8879726-junior-sdr", "",
                       "Mon, 14 Dec 2026 10:21:11 +0100"),
            self._item("B", "https://careers.keepit.com/jobs/8868049-sdr-switzerland", "",
                       "Mon, 14 Dec 2026 10:21:11 +0100"),
        ])
        jobs, _ = self._run(feed)
        self.assertEqual([j["id"] for j in jobs],
                         ["teamtailor:careers.keepit.com:8879726",
                          "teamtailor:careers.keepit.com:8868049"])


class TestTeamtailorDescribe(JobPageDescribeCase, unittest.TestCase):
    """The job page carries a JobPosting whose description is the feed item's own
    (careers.keepit.com, careers.kensingtonhealth.org, 2026-12-21)."""

    MODULE = teamtailor
    BOARD = {"type": "teamtailor", "url": "https://careers.keepit.com/jobs"}
    JOB_URL = "https://careers.keepit.com/jobs/8905750-regional-partner-manager-uk-i"


class TestRecruitee(AdapterTestCase):
    """A Recruitee career site serves every published offer as JSON at
    <tenant>.recruitee.com/api/offers/ (shaped like huaweicanada.recruitee.com)."""

    HOST = "huaweicanada.recruitee.com"

    @staticmethod
    def _place(city, state, country):
        return {"city": city, "state": state, "country": country,
                "name": f"{city}, 300 Hagey Boulevard", "country_code": "CA"}

    @classmethod
    def _offer(cls, oid, slug, title, places, location="", published="2026-12-11 14:02:43 UTC",
               **extra):
        offer = {"id": oid, "guid": f"g{oid}", "slug": slug, "title": title,
                 "location": location, "locations": places,
                 "city": "", "country": "", "state_name": "", "remote": False,
                 "published_at": published, "created_at": "2026-12-08 19:33:16 UTC",
                 "careers_url": f"https://{cls.HOST}/o/{slug}",
                 "company_name": "Huawei Technologies Canada Co., Ltd.",
                 "status": "published"}
        offer.update(extra)
        return offer

    def _run(self, offers, url="https://huaweicanada.recruitee.com/", **board):
        return self.run_adapter(
            recruitee, recruitee.fetch_recruitee, {"url": url, **board},
            [("GET", f"{self.HOST}/api/offers/", jresp(payload={"offers": offers}))])

    def test_normalizes_several_offers(self):
        jobs, fake = self._run([
            self._offer(2861287, "intern-engineer-ml-infrastructure",
                        "  Intern Engineer - ML Infrastructure  ",
                        [self._place("Waterloo", "Ontario", "Canada")],
                        location="Waterloo, Ontario, Canada"),
            # A multi-location offer; the API's own `location` string names only
            # the first, and its city carries a stray trailing space.
            self._offer(2363057, "senior-researcher", "Senior Researcher",
                        [self._place("Montréal ", "Quebec", "Canada"),
                         self._place("Edmonton", "Alberta", "Canada"),
                         self._place("Montréal", "Quebec", "Canada")],
                        location="Montréal , Quebec, Canada",
                        published="2026-11-30 09:00:00 UTC"),
        ])
        self.assert_contract(jobs)
        self.assertEqual(len(fake.calls), 1)
        self.assertEqual(
            [(j["id"], j["title"], j["location"], j["posted"]) for j in jobs],
            [("recruitee:huaweicanada.recruitee.com:2861287",
              "Intern Engineer - ML Infrastructure",
              "Waterloo, Ontario, Canada", "2026-12-11"),
             ("recruitee:huaweicanada.recruitee.com:2363057", "Senior Researcher",
              "Montréal, Quebec, Canada; Edmonton, Alberta, Canada", "2026-11-30")])
        self.assertEqual(
            jobs[0]["url"],
            "https://huaweicanada.recruitee.com/o/intern-engineer-ml-infrastructure")
        self.assertEqual({j["company"] for j in jobs},
                         {"Huawei Technologies Canada Co., Ltd."})

    def test_offer_without_locations_list_falls_back(self):
        jobs, _ = self._run([
            self._offer(1, "a", "A", [], location="Markham, Ontario, Canada"),
            self._offer(2, "b", "B", [], city="Ottawa ", state_name="Ontario",
                        country="Canada"),
            self._offer(3, "c", "C", [], remote=True),
        ])
        self.assert_contract(jobs)
        self.assertEqual([j["location"] for j in jobs],
                         ["Markham, Ontario, Canada", "Ottawa, Ontario, Canada", "Remote"])

    def test_offer_without_careers_url_or_publish_date_falls_back(self):
        jobs, _ = self._run(
            [self._offer(7, "data-analyst", "Data Analyst",
                         [self._place("Markham", "Ontario", "Canada")],
                         careers_url=None, published_at=None)],
            name="Huawei Canada")
        self.assert_contract(jobs)
        self.assertEqual(jobs[0]["url"],
                         "https://huaweicanada.recruitee.com/o/data-analyst")
        self.assertEqual(jobs[0]["posted"], "2026-12-08")
        self.assertEqual(jobs[0]["company"], "Huawei Canada")

    def test_empty_board(self):
        jobs, _ = self._run([])
        self.assertEqual(jobs, [])


class TestRecruiteeDescribe(JobPageDescribeCase, unittest.TestCase):
    """The offer page carries a JobPosting (huaweicanada.recruitee.com, 2026-12-20)."""

    MODULE = recruitee
    BOARD = {"type": "recruitee", "url": "https://huaweicanada.recruitee.com/"}
    JOB_URL = "https://huaweicanada.recruitee.com/o/intern-engineer-ml-infrastructure"


class TestPinpoint(AdapterTestCase):
    """A Pinpoint career site serves every published posting as JSON at
    <origin>/postings.json, on its <company>.pinpointhq.com tenant or on the
    company's own domain (shaped like www.lifeatvena.com)."""

    HOST = "www.lifeatvena.com"

    @classmethod
    def _posting(cls, pid, title, city, province, name, workplace="onsite", **extra):
        uuid = f"8119f524-4c19-4796-a487-{pid:012d}"
        posting = {"id": str(pid), "title": title,
                   "url": f"https://{cls.HOST}/en/postings/{uuid}",
                   "path": f"/en/postings/{uuid}",
                   "workplace_type": workplace, "deadline_at": None,
                   "job": {"id": str(pid + 6000), "requisition_id": "PIN-0365"},
                   "location": {"id": "52875", "city": city, "province": province,
                                "name": name, "postal_code": "", "street_address": ""}}
        posting.update(extra)
        return posting

    def _run(self, postings, url="https://www.lifeatvena.com/", host=HOST, **board):
        return self.run_adapter(
            pinpoint, pinpoint.fetch_pinpoint, {"url": url, **board},
            [("GET", f"{host}/postings.json", jresp(payload={"data": postings}))])

    def test_normalizes_postings_on_a_custom_domain(self):
        jobs, fake = self._run([
            self._posting(630255, "  Product Manager, Integrations ", "Canada", "Canada",
                          "Canada - Remote (0002)", workplace="remote"),
            # The city and province name no country; only the tenant's label does.
            self._posting(535066, "Staff Technical Lead, Back End [Java]", "Pune",
                          "Maharashtra", "India - Resident - Pune"),
        ], name="Vena")
        self.assert_contract(jobs)
        self.assertEqual(len(fake.calls), 1)
        self.assertEqual(
            [(j["id"], j["title"], j["location"], j["posted"], j["company"]) for j in jobs],
            [("pinpoint:www.lifeatvena.com:630255", "Product Manager, Integrations",
              "Canada (Canada - Remote (0002))", "", "Vena"),
             ("pinpoint:www.lifeatvena.com:535066", "Staff Technical Lead, Back End [Java]",
              "Pune, Maharashtra (India - Resident - Pune)", "", "Vena")])
        self.assertEqual(jobs[0]["url"], "https://www.lifeatvena.com/en/postings/"
                                         "8119f524-4c19-4796-a487-000000630255")

    def test_location_variants(self):
        jobs, _ = self._run([
            # workwithus.pinpointhq.com: the label is just the workplace type.
            self._posting(1, "A", "London", "London", "Remote", workplace="remote"),
            self._posting(2, "B", "Toronto", "Ontario", "Toronto, Ontario"),
            self._posting(3, "C", "", "", "Waterloo HQ"),
            self._posting(4, "D", "", "", "", workplace="remote"),
            self._posting(5, "E", "", "", "", location=None, workplace="remote"),
            self._posting(6, "F", None, None, None),
        ])
        self.assert_contract(jobs)
        self.assertEqual([j["location"] for j in jobs],
                         ["London (Remote)", "Toronto, Ontario", "Waterloo HQ",
                          "Remote", "Remote", ""])

    def test_tenant_host_without_name_or_posting_url_falls_back(self):
        jobs, _ = self._run(
            [self._posting(7, "Data Analyst", "Ottawa", "Ontario", "Ottawa",
                           url=None, path="/postings/abc-123")],
            url="https://vena.pinpointhq.com/", host="vena.pinpointhq.com")
        self.assert_contract(jobs)
        self.assertEqual(jobs[0]["id"], "pinpoint:vena.pinpointhq.com:7")
        self.assertEqual(jobs[0]["url"], "https://vena.pinpointhq.com/postings/abc-123")
        self.assertEqual(jobs[0]["company"], "vena.pinpointhq.com")

    def test_empty_board(self):
        jobs, _ = self._run([])
        self.assertEqual(jobs, [])


class TestPinpointDescribe(JobPageDescribeCase, unittest.TestCase):
    """The posting page carries a JobPosting with every part postings.json sends
    (description, responsibilities, skills, benefits) under their headings; a posting's
    own .json answers 406 (www.lifeatvena.com, 2026-12-21)."""

    MODULE = pinpoint
    BOARD = {"type": "pinpoint", "url": "https://www.lifeatvena.com/"}
    JOB_URL = "https://www.lifeatvena.com/en/postings/8119f524-4c19-4796-a487-a7f80a8707c7"


if __name__ == "__main__":
    unittest.main()
