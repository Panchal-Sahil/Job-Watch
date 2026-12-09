"""Checkable rules from CODING_STANDARDS.md, enforced as tests (offline, stdlib only).

Runtime code imports only the stdlib plus `requests`; tests import only the stdlib.
First-party modules (adapters, probe, jobwatch, tests, ...) are always allowed.
"""

import ast
import functools
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# urllib3 is a hard dependency of requests, so `pip install requests` brings it along
# (adapters/common.py takes `Retry` from it).
RUNTIME_DEPS = {"requests", "urllib3"}


@functools.cache
def repo_python_files():
    """Tracked and new-but-unignored .py paths; ignored dirs (output/, .claude/) stay out."""
    out = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard",
                          "*.py"], cwd=ROOT, check=True, capture_output=True, text=True).stdout
    return tuple(out.split())


def first_party():
    """Top-level module names this repo provides: `jobwatch`, `adapters`, `tests`, ..."""
    return {path.split("/")[0].removesuffix(".py") for path in repo_python_files()}


def foreign_imports(source, allowed):
    """(line, module) for each absolute import outside the stdlib and `allowed`."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            names = [node.module]
        else:
            continue
        for name in names:
            top = name.split(".")[0]
            if top not in sys.stdlib_module_names and top not in allowed:
                found.append((node.lineno, top))
    return sorted(found)


class TestForeignImports(unittest.TestCase):
    def test_flags_a_third_party_import(self):
        self.assertEqual(foreign_imports("import os\nimport pytest\n", allowed=set()),
                         [(2, "pytest")])

    def test_flags_from_imports_nested_in_functions(self):
        source = "def f():\n    from requests.adapters import HTTPAdapter\n"
        self.assertEqual(foreign_imports(source, allowed=set()), [(2, "requests")])
        self.assertEqual(foreign_imports(source, allowed={"requests"}), [])

    def test_ignores_relative_imports(self):
        self.assertEqual(foreign_imports("from . import common\n", allowed=set()), [])


class TestRepoImports(unittest.TestCase):
    def assert_no_foreign_imports(self, files, allowed):
        self.assertTrue(files, "no files scanned")
        offenders = [f"{path}:{line}: {module}"
                     for path in files
                     for line, module in foreign_imports((ROOT / path).read_text(), allowed)]
        self.assertEqual(offenders, [])

    def test_runtime_code_imports_only_stdlib_and_requests(self):
        runtime = [p for p in repo_python_files() if not p.startswith("tests/")]
        self.assert_no_foreign_imports(runtime, first_party() | RUNTIME_DEPS)

    def test_tests_import_only_stdlib(self):
        tests = [p for p in repo_python_files() if p.startswith("tests/")]
        self.assert_no_foreign_imports(tests, first_party())


if __name__ == "__main__":
    unittest.main()
