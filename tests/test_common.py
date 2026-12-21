"""The shared description helpers in adapters/common.py: a job page's schema.org
JobPosting description (page_description), and HTML to plain text (html_to_text)."""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from adapters import common
from tests import fakehttp
from tests.fakehttp import jresp

URL = "https://jobs.example.com/posting/42"


def ld(data):
    """One ld+json block holding `data`, written as a site would."""
    return f'<script type="application/ld+json">{json.dumps(data)}</script>'


def posting(description="<p>Build things.</p>"):
    return {"@context": "https://schema.org", "@type": "JobPosting",
            "title": "Intern", "description": description}


class TestPageDescription(unittest.TestCase):

    def describe(self, html, **response):
        with fakehttp.offline(common, [("GET", URL, jresp(text=html, **response))]):
            return common.page_description(URL)

    def test_single_object(self):
        html = f"<html><head>{ld(posting())}</head><body>Apply now</body></html>"
        self.assertEqual(self.describe(html), "Build things.")

    def test_list_of_objects(self):
        org = {"@type": "Organization", "name": "Acme", "description": "We make anvils."}
        self.assertEqual(self.describe(ld([org, posting()])), "Build things.")

    def test_graph(self):
        page = {"@context": "https://schema.org", "@graph": [
            {"@type": "WebPage", "description": "Careers at Acme"},
            {"@type": "JobPosting", "description": "<p>Build things.</p>"}]}
        self.assertEqual(self.describe(ld(page)), "Build things.")

    def test_type_given_as_a_list(self):
        job = {**posting(), "@type": ["JobPosting", "Thing"]}
        self.assertEqual(self.describe(ld(job)), "Build things.")

    def test_first_job_posting_across_blocks(self):
        crumbs = {"@type": "BreadcrumbList", "description": "Home > Jobs"}
        html = ld(crumbs) + ld(posting("First")) + ld(posting("Second"))
        self.assertEqual(self.describe(html), "First")

    def test_only_other_types_is_blank(self):
        html = ld({"@type": "Organization", "description": "We make anvils."})
        self.assertEqual(self.describe(html), "")

    def test_description_that_is_not_text_is_blank(self):
        for description in [["a", "b"], {"text": "a"}, 42]:
            with self.subTest(description=description):
                self.assertEqual(self.describe(ld(posting(description))), "")

    def test_no_ld_json_is_blank(self):
        html = '<script type="application/json">{"description": "x"}</script><p>Hi</p>'
        self.assertEqual(self.describe(html), "")

    def test_malformed_json_is_blank(self):
        html = '<script type="application/ld+json">{"@type": "JobPosting", </script>'
        self.assertEqual(self.describe(html), "")

    def test_malformed_block_skipped_for_a_later_one(self):
        html = '<script type="application/ld+json">{oops</script>' + ld(posting())
        self.assertEqual(self.describe(html), "Build things.")

    def test_script_tag_written_other_ways(self):
        body = json.dumps(posting())
        for tag in ["<script type='application/ld+json'>",
                    '<SCRIPT data-n-head="1" TYPE="application/ld+json" id="jp">',
                    '<script type=application/ld+json>']:
            with self.subTest(tag=tag):
                self.assertEqual(self.describe(f"{tag}\n{body}\n</script>"), "Build things.")

    def test_page_without_a_charset_is_read_as_utf8(self):
        """Workday's job page is text/html with no charset, which requests decodes as
        ISO-8859-1: an en dash came out as "â\\x80\\x93" (SOTI, 2026-12-20)."""
        html = ld(posting("Hybrid – Mondays")).replace("\\u2013", "–")
        self.assertEqual(self.describe("", body=html.encode(),
                                       headers={"Content-Type": "text/html"}),
                         "Hybrid – Mondays")

    def test_declared_charset_is_kept(self):
        html = ld(posting("Café")).replace("\\u00e9", "é")
        self.assertEqual(self.describe("", body=html.encode("latin-1"),
                                       headers={"Content-Type": "text/html; charset=ISO-8859-1"}),
                         "Café")

    def test_failing_response_raises(self):
        with self.assertRaises(RuntimeError):  # FakeResponse.raise_for_status
            self.describe("Not found", status=404)


class TestElementsHtml(unittest.TestCase):
    """The markup a job page marks its description with: each matched element's inner
    HTML, whole."""

    def by_class(self, name):
        return lambda tag, attrs: common.has_class(attrs, name)

    def test_nested_same_tag_does_not_end_the_element(self):
        page = ('<div class="desc"><div style="all: unset;"><p>A &amp; B</p></div>'
                '<br/><p>C</p></div><div>After</div>')
        self.assertEqual(common.elements_html(page, self.by_class("desc")),
                         ['<div style="all: unset;"><p>A &amp; B</p></div><br/><p>C</p>'])

    def test_class_is_matched_whole(self):
        """Taleo BE's sidebar summary is `well oracletaleocwsv2-job-description`."""
        page = ('<div class="well x-job-description">Sidebar</div>'
                '<div class="job-description main">The posting</div>')
        self.assertEqual(common.elements_html(page, self.by_class("job-description")),
                         ["The posting"])

    def test_class_named_only_in_css_is_no_element(self):
        page = "<style>.desc ul {padding: 0}</style><p>No posting</p>"
        self.assertEqual(common.elements_html(page, self.by_class("desc")), [])

    def test_empty_element_does_not_take_the_next_ones_text(self):
        page = '<section class="desc"></section><section>Other</section>'
        self.assertEqual(common.elements_html(page, self.by_class("desc")), [""])

    def test_valueless_attribute(self):
        page = '<div class="desc" ng-non-bindable>Text</div>'
        self.assertEqual(common.elements_html(page, lambda tag, attrs: "ng-non-bindable" in attrs),
                         ["Text"])


class TestJsUnescape(unittest.TestCase):
    def test_decodes_a_js_string_literals_escapes(self):
        """Hex and unicode escapes give their character; any other escaped character
        stands for itself (Zoho Recruit's embedded jobs record, 2026-12-21)."""
        literal = (r"{\x22a\x22:\x22<p id=\\\x22d\\\x22>x \x26amp; caf\u00e9<\\\/p>\x22,"
                   r"\x22b\x22:\x222026\-11\x22}")
        self.assertEqual(common.js_unescape(literal),
                         r'{"a":"<p id=\"d\">x &amp; café<\/p>","b":"2026-11"}')


class TestHtmlToText(unittest.TestCase):

    def test_paragraphs_and_headings_are_separated_by_a_blank_line(self):
        html = "<h2>About us</h2><p>We make anvils.</p><div>Since 1902.</div>"
        self.assertEqual(common.html_to_text(html),
                         "About us\n\nWe make anvils.\n\nSince 1902.")

    def test_list_items_are_bulleted_lines(self):
        html = "<p>You have:</p><ul><li>Python</li><li><p>SQL &amp; dbt</p></li></ul><p>Apply.</p>"
        self.assertEqual(common.html_to_text(html),
                         "You have:\n\n- Python\n- SQL & dbt\n\nApply.")

    def test_nested_list_items_are_lines_too(self):
        html = "<ul><li>A<ul><li>B</li><li>C</li></ul></li><li>D</li></ul><p>After</p>"
        self.assertEqual(common.html_to_text(html), "- A\n- B\n- C\n- D\n\nAfter")

    def test_table_cells_are_kept_apart(self):
        html = "<table><tr><th>Pay</th><th>Hours</th></tr><tr><td>$25</td><td>40</td></tr></table>"
        self.assertEqual(common.html_to_text(html), "Pay Hours\n$25 40")

    def test_br_is_a_line_break(self):
        self.assertEqual(common.html_to_text("<p>Line one<br>Line two<br/></p>"),
                         "Line one\nLine two")

    def test_two_brs_are_a_paragraph_break(self):
        self.assertEqual(common.html_to_text("Intro<br><br>Duties<br><br><br>Perks"),
                         "Intro\n\nDuties\n\nPerks")

    def test_inline_tags_do_not_break_the_line(self):
        html = '<p>Work <b>with</b> <span style="x">our</span> <a href="/t">team</a>.</p>'
        self.assertEqual(common.html_to_text(html), "Work with our team.")

    def test_entities_are_decoded(self):
        self.assertEqual(common.html_to_text("<p>SOTI&#8217;s R&amp;D &lt;team&gt;&nbsp;now</p>"),
                         "SOTI’s R&D <team> now")

    def test_whitespace_is_collapsed(self):
        html = "<p>\n   Build\t\tthings\n   that\u00a0\u00a0last.  </p>\n\n   <p> Next </p>"
        self.assertEqual(common.html_to_text(html), "Build things that last.\n\nNext")

    def test_empty_paragraphs_add_no_blank_lines(self):
        """SOTI's descriptions open with runs of empty <p> (2026-12-20)."""
        html = "<p></p><p style='a'> </p><p><br></p><p>Join us</p><p></p><p>Now</p>"
        self.assertEqual(common.html_to_text(html), "Join us\n\nNow")

    def test_script_and_style_are_dropped(self):
        html = "<style>p {color: red}</style><p>Hello</p><script>track()</script>"
        self.assertEqual(common.html_to_text(html), "Hello")

    def test_plain_text_is_kept(self):
        self.assertEqual(common.html_to_text("  Already plain,\n text. "), "Already plain, text.")

    def test_blank(self):
        self.assertEqual(common.html_to_text(""), "")


if __name__ == "__main__":
    unittest.main()
