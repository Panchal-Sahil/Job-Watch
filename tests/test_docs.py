"""Checks on the public docs (offline, stdlib only).

README.md's supported-platforms list is the type list GitHub visitors see, so it must
name exactly the adapters registered in `adapters.ADAPTERS`.
"""

import re
import unittest
from pathlib import Path

from adapters import ADAPTERS

ROOT = Path(__file__).resolve().parent.parent
TYPES_HEADING = "## Supported platforms"
PUBLIC_DOCS = ("README.md", "GUIDE.md")


def listed_types(markdown):
    """Backticked lowercase words in the body rows of the supported-platforms table."""
    _, found, rest = markdown.partition(TYPES_HEADING + "\n")
    if not found:
        return []
    section = re.split(r"^## ", rest, maxsplit=1, flags=re.M)[0]
    rows = [line for line in section.splitlines() if line.startswith("|")]
    return re.findall(r"`([a-z]+)`", "\n".join(rows[2:]))  # past header + separator


class TestListedTypes(unittest.TestCase):
    def test_reads_only_its_own_section(self):
        doc = (f"`intro`\n{TYPES_HEADING}\nEach board has a `type`.\n\n"
               "| ATS | `type` |\n|-----|--------|\n| Lever | `lever` |\n| Taleo | `taleo` |\n"
               "## Quickstart\n| `later` |\n")
        self.assertEqual(listed_types(doc), ["lever", "taleo"])

    def test_missing_section_lists_nothing(self):
        self.assertEqual(listed_types("# Title\n`lever`\n"), [])


class TestReadme(unittest.TestCase):
    def setUp(self):
        self.readme = (ROOT / "README.md").read_text(encoding="utf-8")

    def test_lists_every_registered_type_once(self):
        types = listed_types(self.readme)
        self.assertEqual(sorted(types), sorted(ADAPTERS),
                         f"missing {sorted(set(ADAPTERS) - set(types))}, "
                         f"extra {sorted(set(types) - set(ADAPTERS))}")

    def test_public_docs_have_no_home_directory_path(self):
        for name in PUBLIC_DOCS:
            text = (ROOT / name).read_text(encoding="utf-8")
            with self.subTest(doc=name):
                self.assertIsNone(re.search(r"/home/|/Users/|~/", text))


if __name__ == "__main__":
    unittest.main()
