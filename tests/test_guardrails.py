"""The agent guard hook (.claude/hooks/guardrails.py): what it blocks and lets through.

Feeds the hook's main() the JSON Claude Code sends on stdin; exit code 2 means blocked.
"""

import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HOOK = Path(__file__).resolve().parent.parent / ".claude" / "hooks" / "guardrails.py"
_spec = importlib.util.spec_from_file_location("guardrails", HOOK)
guardrails = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(guardrails)


def make_repo(branch):
    root = tempfile.mkdtemp()
    subprocess.run(["git", "init", "-q", "-b", branch, root], check=True)
    return root


class GuardTest(unittest.TestCase):
    def setUp(self):
        self.project = make_repo("fix/thing")

    def run_hook(self, tool, tool_input, session="s1", project=None):
        payload = {"tool_name": tool, "tool_input": tool_input, "session_id": session,
                   "cwd": project or self.project}
        old_cwd = os.getcwd()
        os.chdir(project or self.project)
        try:
            with mock.patch.dict(os.environ, CLAUDE_PROJECT_DIR=project or self.project), \
                    mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))), \
                    contextlib.redirect_stderr(io.StringIO()):
                try:
                    return guardrails.main()
                except SystemExit as exc:
                    return exc.code
        finally:
            os.chdir(old_cwd)

    def bash(self, command, **kw):
        return self.run_hook("Bash", {"command": command}, **kw)

    def test_blocks_dangerous_git_and_gh(self):
        for command in [
            "git push --force origin fix/thing",
            "git push -f origin fix/thing",
            "git push --force-with-lease",
            "git push origin +fix/thing",
            "git push origin main",
            "git push origin HEAD:main",
            "git push origin fix/thing:refs/heads/main",
            "git -C . push -d origin main",
            "git reset --hard origin/main",
            "git branch -D old",
            "git branch --delete --force old",
            "gh pr merge 12 --auto --squash --admin",
            "gh repo edit --enable-auto-merge",
            "gh api -X PUT repos/o/r/branches/main/protection --input p.json",
            "gh api repos/o/r/branches/main/protection/enforce_admins -X DELETE",
            "gh api repos/o/r/rulesets -f name=x",
            "git status && git push --force",
        ]:
            with self.subTest(command=command):
                self.assertEqual(self.bash(command), 2)

    def test_allows_feature_branch_work(self):
        for command in [
            "git push -u origin fix/thing",
            "git push origin HEAD",
            "git push",
            "git push origin --delete fix/old",
            "git reset --soft HEAD~1",
            "git branch -d merged",
            "gh pr merge 12 --auto --squash",
            "gh api repos/o/r/branches/main/protection --jq .enforce_admins.enabled",
            "gh pr create --body-file body.md",
            "python3 -m unittest discover -s tests",
        ]:
            with self.subTest(command=command):
                self.assertEqual(self.bash(command), 0)

    def test_bare_push_on_main_is_blocked(self):
        on_main = make_repo("main")
        self.assertEqual(self.bash("git push", project=on_main), 2)
        self.assertEqual(self.bash("git push origin HEAD", project=on_main), 2)

    def test_local_only_files_guarded_only_for_the_queue_session(self):
        claude_md = os.path.join(self.project, "CLAUDE.md")
        memory = os.path.expanduser("~/.claude/projects/-x/memory/note.md")
        edit = lambda path, session: self.run_hook("Write", {"file_path": path, "content": "x"},
                                                   session=session)
        self.assertEqual(edit(claude_md, "s1"), 0)  # no marker: no guard
        Path(self.project, ".git", "work-queue.active").write_text("s1\n")
        self.assertEqual(edit(claude_md, "s1"), 2)
        self.assertEqual(edit(memory, "s1"), 2)
        self.assertEqual(edit(".claude/settings.json", "s1"), 2)
        self.assertEqual(edit("adapters/gem.py", "s1"), 0)
        self.assertEqual(edit(claude_md, "other-session"), 0)
        self.assertEqual(self.bash("echo hi >> CLAUDE.md"), 2)
        self.assertEqual(self.bash("rm .git/work-queue.active"), 2)
        self.assertEqual(self.bash("cat CLAUDE.md"), 0)


if __name__ == "__main__":
    unittest.main()
