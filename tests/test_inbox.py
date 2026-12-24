"""The inbox step through its entry points, mainly inbox.send and inbox.preview
(offline, stdlib only).

Jobs, a typed answer, a temp folder and a description lookup go in; the files in the
folder and what comes back are checked. No test starts a real program.
"""

import os
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import inbox


def job(jid="greenhouse:acme:4123", title="Software Intern", company="Acme",
        location="Toronto, ON", posted="2026-12-01"):
    return {"id": jid, "title": title, "location": location, "posted": posted,
            "url": f"https://jobs.example/{jid}", "company": company}


def no_description(job):
    return ""


class InboxCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)

    def send(self, jobs, answer, describe=no_description):
        return inbox.send(jobs, answer, self.folder, describe)

    def names(self):
        return sorted(p.name for p in self.folder.iterdir())


FIVE = [job(jid=f"lever:{n}", company=f"Co{n}") for n in range(1, 6)]


class TestAnswer(InboxCase):
    def picks(self, answer):
        """The companies whose files `answer` writes, in the order send returns them."""
        written = self.send(FIVE, answer)
        for w in written:
            w.path.unlink()
        return [w.path.name.split("-")[0] for w in written]

    def test_accepted_answers(self):
        for answer, want in [
                ("3", ["Co3"]),
                ("1 3 5", ["Co1", "Co3", "Co5"]),
                ("2-4", ["Co2", "Co3", "Co4"]),
                ("1, 3,5", ["Co1", "Co3", "Co5"]),
                ("  5\t1 ", ["Co1", "Co5"]),          # shown order, whatever the typed order
                ("1-3 2 3", ["Co1", "Co2", "Co3"]),   # each job once
                ("4-4", ["Co4"]),
                ("all", ["Co1", "Co2", "Co3", "Co4", "Co5"]),
                (" ALL ", ["Co1", "Co2", "Co3", "Co4", "Co5"]),
                ("2 all", ["Co1", "Co2", "Co3", "Co4", "Co5"])]:
            with self.subTest(answer=answer):
                self.assertEqual(self.picks(answer), want)

    def test_enter_sends_nothing(self):
        for answer in ("", "   ", "\n", " , "):
            with self.subTest(answer=answer):
                self.assertEqual(self.send(FIVE, answer), [])
                self.assertEqual(self.names(), [])

    def test_a_bad_answer_applies_nothing(self):
        for answer in ("6", "0", "-1", "1 6", "4-2", "2-9", "x", "1 x", "1-", "1--3",
                       "1.5", "all3", "١"):
            with self.subTest(answer=answer):
                with self.assertRaises(inbox.InvalidAnswer):
                    self.send(FIVE, answer)
                self.assertEqual(self.names(), [])


class TestNaming(InboxCase):
    def name(self, **fields):
        [written] = self.send([job(**fields)], "1")
        written.path.unlink()
        return written.path.name

    def test_company_dash_role_in_word_initial_capitals(self):
        for title, want in [
                ("data scientist", "Acme-DataScientist.md"),
                ("AI Platform Engineer", "Acme-AIPlatformEngineer.md"),   # AI stays AI
                ("Data/ML Engineer – Toronto", "Acme-DataMLEngineerToronto.md"),
                ("Développeur·se logiciel", "Acme-DeveloppeurSeLogiciel.md")]:
            with self.subTest(title=title):
                self.assertEqual(self.name(title=title), want)

    def test_role_drops_the_words_every_match_shares(self):
        for title, want in [
                ("Summer AI Data Scientist Intern", "AIDataScientist"),
                ("Software Engineer Intern, Summer 2027 - Toronto", "SoftwareEngineerToronto"),
                ("software engineer, co-op (Fall 2027)", "SoftwareEngineer"),
                ("2027 Summer Co-Ops - Data Analytics", "DataAnalytics"),
                ("Internship/Co-Op, Analytics (4 Months)", "Analytics"),
                ("Identity and Access Management Student", "IdentityAccessManagement"),
                ("Stagiaire en ingénierie des données", "IngenierieDonnees"),
                ("Engineer II, Interns Program", "EngineerIIProgram")]:   # only years go
            with self.subTest(title=title):
                self.assertEqual(self.name(title=title), f"Acme-{want}.md")

    def test_an_all_filler_title_keeps_its_words(self):
        self.assertEqual(self.name(title="Summer Intern 2027"), "Acme-SummerIntern2027.md")

    def test_company_keeps_only_ascii_letters_and_digits(self):
        for company, want in [("AT&T", "ATT"), ("Société Générale", "SocieteGenerale"),
                              ("3M Co.", "3MCo"), ("Acme-Corp", "AcmeCorp")]:
            with self.subTest(company=company):
                self.assertEqual(self.name(company=company), f"{want}-Software.md")

    def test_an_empty_part_gets_a_fixed_word(self):
        self.assertEqual(self.name(company="株式会社", title="インターン"), "Company-Job.md")
        self.assertEqual(self.name(company="", title="!!!"), "Company-Job.md")

    def test_role_is_cut_at_a_word_near_24_characters(self):
        title = "Intern, Software Development Engineer in Test, Cloud Infrastructure"
        self.assertEqual(self.name(title=title), "Acme-SoftwareDevelopment.md")
        self.assertEqual(self.name(title="x" * 50), "Acme-X" + "x" * 23 + ".md")

    def test_names_have_exactly_one_hyphen_and_only_letters_and_digits(self):
        name = self.name(company="Ünïcödé — Labs, Inc.", title="Co-op: R&D / QA — 2027")
        self.assertRegex(name, r"^[A-Za-z0-9]+-[A-Za-z0-9]+\.md$")


class TestCollisions(InboxCase):
    def existing(self, name, text="edited by hand\n"):
        (self.folder / name).write_text(text, encoding="utf-8")

    def written(self, jobs, answer="all"):
        return [w.path.name for w in self.send(jobs, answer)]

    def test_a_taken_name_gets_the_site_ids_trailing_digits(self):
        self.existing("Acme-Software.md")
        self.assertEqual(self.written([job(jid="workday:R-2026_00417")]),
                         ["Acme-Software00417.md"])

    def test_too_few_trailing_digits_go_straight_to_the_counter(self):
        # A UUID's last hex character, or a short run, isn't a requisition number.
        for jid in ("lever:acceldata:3b6d3dfe-5e49-41c9-98a5-f732fa63fdf4",
                    "ashby:acme:7f1c-042", "gem:acme:abc-def", "acme2026:x"):
            with self.subTest(id=jid):
                self.existing("Acme-Software.md")
                [name] = self.written([job(jid=jid)])
                self.assertEqual(name, "Acme-Software2.md")
                (self.folder / name).unlink()

    def test_an_existing_file_is_never_touched(self):
        self.existing("Acme-Software.md")
        self.existing("Acme-Software4123.md", "also mine\n")
        self.assertEqual(self.written([job()]), ["Acme-Software2.md"])
        self.assertEqual((self.folder / "Acme-Software.md").read_text(encoding="utf-8"),
                         "edited by hand\n")
        self.assertEqual((self.folder / "Acme-Software4123.md").read_text(encoding="utf-8"),
                         "also mine\n")

    def test_a_dangling_link_counts_as_taken(self):
        (self.folder / "Acme-Software.md").symlink_to(self.folder / "gone.md")
        self.assertEqual(self.written([job()]), ["Acme-Software4123.md"])
        self.assertTrue((self.folder / "Acme-Software.md").is_symlink())

    def test_the_counter_climbs_past_every_taken_name(self):
        for name in ("Acme-Software.md", "Acme-Software2.md",
                     "Acme-Software3.md"):
            self.existing(name)
        self.assertEqual(self.written([job(jid="gem:abc-def")]), ["Acme-Software4.md"])

    def test_a_batch_never_collides_with_itself(self):
        jobs = [job(jid="greenhouse:acme:4123"), job(jid="workday:acme:R4123"),
                job(jid="ashby:acme:x"), job(jid="greenhouse:acme:4567")]
        self.assertEqual(self.written(jobs), [
            "Acme-Software.md", "Acme-Software4123.md",
            "Acme-Software2.md", "Acme-Software4567.md"])
        self.assertEqual(len(self.names()), 4)


class TestContent(InboxCase):
    def test_placeholder_file_without_a_description(self):
        [written] = self.send([job()], "1")
        self.assertEqual(written.path, self.folder / "Acme-Software.md")
        self.assertFalse(written.described)
        self.assertEqual(written.path.read_text(encoding="utf-8"), (
            "Software Intern\n"
            "Company: Acme\n"
            "Location: Toronto, ON\n"
            "Posted: 2026-12-01\n"
            "URL: https://jobs.example/greenhouse:acme:4123\n"
            "\n"
            "Description not fetched — paste it from the link above.\n"))

    def test_description_follows_the_header(self):
        [written] = self.send([job()], "1", describe=lambda j: "Build things.\n\n- Python")
        self.assertTrue(written.described)
        self.assertTrue(written.path.read_text(encoding="utf-8").endswith(
            "URL: https://jobs.example/greenhouse:acme:4123\n\nBuild things.\n\n- Python\n"))

    def test_blank_location_reads_location_unknown(self):
        for loc in ("", "  ", None):
            with self.subTest(location=loc):
                [written] = self.send([job(jid=f"x:{loc!r}", location=loc)], "1")
                self.assertIn("\nLocation: location unknown\n",
                              written.path.read_text(encoding="utf-8"))
                written.path.unlink()


class TestLookup(InboxCase):
    def test_a_failing_lookup_only_costs_that_job_its_description(self):
        def describe(j):
            if j["company"] == "Bust":
                raise RuntimeError("HTTP 404")
            return f"About {j['company']}."

        jobs = [job(company="Acme"), job(company="Bust"), job(company="Corp")]
        written = self.send(jobs, "all", describe)
        self.assertEqual([(w.path.name, w.described) for w in written], [
            ("Acme-Software.md", True),
            ("Bust-Software.md", False),
            ("Corp-Software.md", True)])
        self.assertIn(inbox.NOT_FETCHED,
                      (self.folder / "Bust-Software.md").read_text(encoding="utf-8"))

    def test_only_picked_jobs_are_looked_up(self):
        asked = []
        self.send([job(company="Acme"), job(company="Bust"), job(company="Corp")], "2",
                  lambda j: asked.append(j["company"]) or "")
        self.assertEqual(asked, ["Bust"])
        self.assertEqual(self.names(), ["Bust-Software.md"])


class TestReport(InboxCase):
    def test_lists_each_file_and_marks_those_missing_a_description(self):
        written = self.send([job(company="Acme"), job(company="Bust")], "1-2",
                            lambda j: "" if j["company"] == "Bust" else "Text.")
        self.assertEqual(inbox.summary_lines(written, self.folder), [
            f"2 file(s) added to {self.folder}:",
            "  + Acme-Software.md",
            "  + Bust-Software.md  (description not fetched)"])

    def test_nothing_picked(self):
        self.assertEqual(inbox.summary_lines([], self.folder), ["Nothing added to the inbox."])


class TestPreviewNumbers(unittest.TestCase):
    def test_p_asks_for_a_preview_of_what_follows(self):
        for answer, want in [("p 1 3 5-7", "1 3 5-7"), ("P all", "all"), ("  p\t2 ", "2"),
                             ("p,1, 3", "1 3"), ("p", ""), (" p , ", "")]:
            with self.subTest(answer=answer):
                self.assertEqual(inbox.preview_numbers(answer), want)

    def test_anything_else_is_a_pick(self):
        for answer in ("", " , ", "1 3", "all", "p1", "1 p", "preview 1"):
            with self.subTest(answer=answer):
                self.assertIsNone(inbox.preview_numbers(answer))


class TestPreview(InboxCase):
    def setUp(self):
        super().setUp()
        self.previews = self.folder / "output" / "preview"  # preview() makes it

    def preview(self, numbers, jobs=FIVE, describe=no_description):
        return inbox.preview(jobs, numbers, self.previews, describe)

    def test_one_file_holds_the_chosen_matches_in_match_order(self):
        jobs = [job(jid="a:1"), job(jid="a:2"),
                job(jid="a:3", title="Data Co-op", company="Bust", location=" ",
                    posted="2026-12-02")]

        def describe(j):
            if j["company"] == "Bust":
                raise RuntimeError("HTTP 404")
            return "Build things.\n\n- Python\n"

        path = self.preview("3, 1", jobs, describe)
        self.assertEqual([p for p in self.previews.iterdir()], [path])
        self.assertEqual(path.suffix, ".md")
        self.assertEqual(path.read_text(encoding="utf-8"), (
            "# 1. Software Intern\n"
            "\n"
            "- Company: Acme\n"
            "- Location: Toronto, ON\n"
            "- Posted: 2026-12-01\n"
            "- URL: https://jobs.example/a:1\n"
            "\n"
            "Build things.\n"
            "\n"
            "- Python\n"
            "\n"
            "---\n"
            "\n"
            "# 3. Data Co-op\n"
            "\n"
            "- Company: Bust\n"
            "- Location: location unknown\n"
            "- Posted: 2026-12-02\n"
            "- URL: https://jobs.example/a:3\n"
            "\n"
            "Description not fetched — read it at the link above.\n"))

    def test_numbers_follow_the_picking_rules(self):
        for numbers, want in [("2-4", [2, 3, 4]), ("5, 1 1-2", [1, 2, 5]),
                              ("ALL", [1, 2, 3, 4, 5])]:
            with self.subTest(numbers=numbers):
                text = self.preview(numbers).read_text(encoding="utf-8")
                shown = [int(line[2]) for line in text.splitlines() if line.startswith("# ")]
                self.assertEqual(shown, want)

    def test_a_bad_answer_previews_nothing_and_says_why(self):
        for numbers, why in [("x", "'x'"), ("1 6", "'6' is outside 1-5"),
                             ("4-2", "'4-2' runs backwards"), ("", "p 1 3 5-7")]:
            with self.subTest(numbers=numbers):
                with self.assertRaises(inbox.InvalidAnswer) as caught:
                    self.preview(numbers)
                self.assertIn(why, str(caught.exception))
                self.assertFalse(self.previews.exists())

    def test_each_preview_is_a_new_file(self):
        paths = {self.preview("1") for _ in range(3)}  # within one second, too
        self.assertEqual(len(paths), 3)
        self.assertEqual(set(self.previews.iterdir()), paths)


class TestKeepDescriptions(InboxCase):
    def test_a_fetched_description_is_reused_and_a_failed_one_retried(self):
        replies = {"Acme": ["About Acme."],
                   "Bust": [RuntimeError("HTTP 503"), "", "About Bust."]}
        asked = []

        def describe(j):
            asked.append(j["company"])
            reply = replies[j["company"]].pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply

        jobs = [job(jid="a:1", company="Acme"), job(jid="a:2", company="Bust")]
        keep = inbox.keep_descriptions(describe)
        for _ in range(2):  # the error, then the blank answer
            text = inbox.preview(jobs, "all", self.folder / "p", keep).read_text("utf-8")
            self.assertIn("About Acme.", text)
            self.assertIn("Description not fetched", text)
        written = self.send(jobs, "all", keep)
        self.assertEqual([w.described for w in written], [True, True])
        self.assertIn("About Acme.", written[0].path.read_text("utf-8"))
        self.assertIn("About Bust.", written[1].path.read_text("utf-8"))
        self.assertEqual(asked, ["Acme", "Bust", "Bust", "Bust"])


class TestOpenFile(unittest.TestCase):
    """Every program start goes to a mock."""

    PATH = Path("/tmp/a folder/preview.md")

    def open(self, command, **run):
        with mock.patch("subprocess.run", **run) as self.run_:
            return inbox.open_file(self.PATH, command)

    def test_the_command_is_split_and_the_path_comes_last(self):
        done = subprocess.CompletedProcess([], 0)
        for command, args in [("code", ["code"]),
                              ("'my editor' --wait  -n", ["my editor", "--wait", "-n"]),
                              ("view; $HOME", ["view;", "$HOME"])]:  # no shell reads it
            with self.subTest(command=command):
                self.assertIsNone(self.open(command, return_value=done))
                [call] = self.run_.call_args_list
                self.assertEqual(call.args, ([*args, str(self.PATH)],))
                self.assertFalse(call.kwargs.get("shell"))

    def test_a_failure_is_returned_not_raised(self):
        failed = subprocess.CompletedProcess([], 3)
        for command, run, why in [
                ("nope", dict(side_effect=FileNotFoundError(2, "No such file")), "No such file"),
                ("code", dict(return_value=failed), "status 3"),
                ("code 'x", {}, "quotation"),
                ("  ", {}, "names no program"),  # never runs the preview file itself
                (["code"], {}, "isn't a string")]:
            with self.subTest(command=command):
                self.assertIn(why, self.open(command, **run))
                if not run:
                    self.run_.assert_not_called()

    def test_ctrl_c_in_the_program_doesnt_end_jobwatch(self):
        def interrupted(args):
            signal.raise_signal(signal.SIGINT)
            return subprocess.CompletedProcess(args, 0)

        before = signal.getsignal(signal.SIGINT)
        self.assertIsNone(self.open("less", side_effect=interrupted))
        self.assertIs(signal.getsignal(signal.SIGINT), before)


if __name__ == "__main__":
    unittest.main()
