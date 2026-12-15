"""Checks on the public docs (offline, stdlib only).

README.md's supported-platforms table is the type list GitHub visitors see, so it must
name exactly the adapters registered in `adapters.ADAPTERS`. The repo is public, so no
doc may carry a personal home-directory path.
"""

import re
import unittest
from pathlib import Path

from adapters import ADAPTERS

ROOT = Path(__file__).resolve().parent.parent
TYPES_HEADING = "## Supported platforms"
PUBLIC_DOCS = ("README.md", "GUIDE.md")


def read_doc(name):
    return (ROOT / name).read_text(encoding="utf-8")


def listed_types(markdown):
    """Backticked lowercase words in the body rows of the supported-platforms table."""
    _, found, rest = markdown.partition(TYPES_HEADING + "\n")
    if not found:
        return []
    section = re.split(r"^## ", rest, maxsplit=1, flags=re.M)[0]
    rows = [line for line in section.splitlines() if line.startswith("|")]
    body = rows[2:]  # a Markdown table opens with a header row and a |---| separator
    return re.findall(r"`([a-z0-9_]+)`", "\n".join(body))


class TestListedTypes(unittest.TestCase):
    def test_reads_only_its_own_section(self):
        doc = (f"`intro`\n{TYPES_HEADING}\nEach board has a `type`.\n\n"
               "| ATS | `type` |\n|-----|--------|\n| Lever | `lever` |\n| Taleo | `taleo` |\n"
               "## Quickstart\n| `later` |\n")
        self.assertEqual(listed_types(doc), ["lever", "taleo"])

    def test_missing_section_lists_nothing(self):
        self.assertEqual(listed_types("# Title\n`lever`\n"), [])


class TestReadme(unittest.TestCase):
    def test_lists_every_registered_type_once(self):
        types = listed_types(read_doc("README.md"))
        self.assertEqual(sorted(types), sorted(ADAPTERS),
                         f"missing {sorted(set(ADAPTERS) - set(types))}, "
                         f"extra {sorted(set(types) - set(ADAPTERS))}")



class TestPublicDocs(unittest.TestCase):
    def test_have_no_home_directory_path(self):
        for name in PUBLIC_DOCS:
            with self.subTest(doc=name):
                self.assertNotRegex(read_doc(name), r"/home/|/Users/|~/")


if __name__ == "__main__":
    unittest.main()
