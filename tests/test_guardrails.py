"""The agent guard hook (.claude/hooks/guardrails.py): what it blocks and lets through.

Feeds the hook's main() the JSON Claude Code sends on stdin; exit code 2 means blocked.
"""

import contextlib
import importlib.util
import io
import json
import os
import shutil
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


class GuardTest(unittest.TestCase):
    def setUp(self):
        self.project = self.make_repo("fix/thing")

    def make_repo(self, branch):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root)
        subprocess.run(["git", "init", "-q", "-b", branch, root], check=True)
        return root

    def run_hook(self, tool, tool_input, queue=False, project=None):
        project = project or self.project
        payload = {"tool_name": tool, "tool_input": tool_input, "session_id": "s1", "cwd": project}
        old_cwd = os.getcwd()
        os.chdir(project)
        try:
            with mock.patch.dict(os.environ, CLAUDE_PROJECT_DIR=project, WORK_QUEUE="1" if queue else ""), \
                    mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))), \
                    contextlib.redirect_stderr(io.StringIO()):
                return guardrails.main()
        finally:
            os.chdir(old_cwd)

    def bash(self, command, **kw):
        return self.run_hook("Bash", {"command": command}, **kw)

    def assert_blocked(self, commands, **kw):
        for command in commands:
            with self.subTest(command=command):
                self.assertEqual(self.bash(command, **kw), 2)

    def assert_allowed(self, commands, **kw):
        for command in commands:
            with self.subTest(command=command):
                self.assertEqual(self.bash(command, **kw), 0)

    def test_blocks_dangerous_git(self):
        self.assert_blocked([
            "git push --force origin fix/thing",
            "git push -f origin fix/thing",
            "git push -uf origin fix/thing",
            "git push --force-with-lease",
            "git push origin +fix/thing",
            "git push origin main",
            "git push origin HEAD:main",
            "git push origin fix/thing:refs/heads/main",
            "git -C . push -d origin main",
            "git push --mirror",
            "git reset --hard origin/main",
            "git branch -D old",
            "git branch -d -f old",
            "git branch --delete --force old",
            "git status && git push --force",
            "git checkout main && git push",
            'bash -c "git push -f"',
            "sh -c 'git reset --hard'",
            "eval git push --force",
        ])

    def test_blocks_gh_bypasses(self):
        self.assert_blocked([
            "gh pr merge 12 --auto --squash --admin",
            "gh repo edit --enable-auto-merge",
            "gh api -X PUT repos/o/r/branches/main/protection --input p.json",
            "gh api repos/o/r/branches/main/protection/enforce_admins -X DELETE",
            "gh api repos/o/r/rulesets -f name=x",
            "gh api --method PATCH repos/o/r -F allow_auto_merge=false",
            "gh api graphql -f query='mutation { deleteBranchProtectionRule(input: {}) { clientMutationId } }'",
        ])

    def test_allows_feature_branch_work(self):
        self.assert_allowed([
            "git push -u origin fix/thing",
            "git push origin HEAD",
            "git push",
            "git push origin fix/thing # not main",
            "git push origin --delete fix/old",
            "git reset --soft HEAD~1",
            "git branch -d merged",
            "git checkout -b fix/next && git push -u origin fix/next",
            'git commit -m "docs: a; git push --force is blocked"',
            "gh pr merge 12 --auto --squash",
            "gh api repos/o/r/branches/main/protection --jq .enforce_admins.enabled",
            "gh api repos/o/r",
            "gh api graphql -f query='{ repository(owner: \"o\", name: \"r\") { branchProtectionRules(first: 5) { nodes { pattern } } } }'",
            "gh pr create --body-file body.md",
            "python3 -m unittest discover -s tests",
        ])

    def test_bare_push_on_main_is_blocked(self):
        on_main = self.make_repo("main")
        self.assert_blocked(["git push", "git push origin HEAD"], project=on_main)

    def test_only_a_queue_session_is_kept_from_merging(self):
        merges = [
            "gh pr merge 12 --auto --squash",
            "bash -c 'gh pr merge 12'",
            "gh api -X PUT repos/o/r/pulls/12/merge",
            "gh api graphql -f query='mutation { enablePullRequestAutoMerge(input: {}) { clientMutationId } }'",
        ]
        self.assert_blocked(merges, queue=True)
        self.assert_allowed(merges)
        self.assert_allowed(["gh pr view 12", "gh pr create --body-file b.md", "gh api repos/o/r/pulls/12"], queue=True)

    def test_local_only_files_guarded_only_in_a_queue_session(self):
        claude_md = os.path.join(self.project, "CLAUDE.md")
        memory = os.path.expanduser("~/.claude/projects/-x/memory/note.md")

        def edit(path, queue=True):
            return self.run_hook("Write", {"file_path": path, "content": "x"}, queue=queue)

        self.assertEqual(edit(claude_md, queue=False), 0)
        self.assertEqual(edit(claude_md), 2)
        self.assertEqual(edit(memory), 2)
        self.assertEqual(edit(".claude/settings.json"), 2)
        self.assertEqual(edit("adapters/gem.py"), 0)
        self.assert_blocked([
            "echo hi >> CLAUDE.md",
            "sed -i s/a/b/ CLAUDE.md",
            "cp /tmp/x CLAUDE.md",
            "python3 -c 'open(\"CLAUDE.md\", \"a\").write(\"x\")'",
        ], queue=True)
        self.assert_allowed([
            "cat CLAUDE.md",
            "grep foo CLAUDE.md 2>/dev/null",
            "git diff origin/main -- .claude/hooks/guardrails.py 2>&1 | head",
            "cp CLAUDE.md /tmp/backup",
            "echo hi > notes.md",
        ], queue=True)

    def test_the_queues_own_folder_is_guarded_in_its_sessions(self):
        folder = os.path.join(tempfile.mkdtemp(), "work-queue")
        os.mkdir(folder)
        self.addCleanup(shutil.rmtree, os.path.dirname(folder))
        link = os.path.join(self.project, "link")
        os.symlink(folder, link)
        gate = os.path.join(folder, "gate.md")
        writes = [f"echo hi > {gate}", f"sed -i s/a/b/ {gate}", f"rm -rf {folder}", f"mv {os.path.dirname(folder)} /tmp/x",
                  "echo hi > link/gate.md", f"python3 -c 'open(\"{gate}\", \"w\")'"]
        with mock.patch.dict(os.environ, WORK_QUEUE_DIR=folder):
            for path in (gate, os.path.join(link, "scripts", "run_queue.py")):
                self.assertEqual(self.run_hook("Edit", {"file_path": path}, queue=True), 2)
                self.assertEqual(self.run_hook("Edit", {"file_path": path}), 0)
            self.assert_blocked(writes, queue=True)
            self.assert_allowed([f"cat {gate}", f"cp {gate} /tmp/x", f"echo hi > {folder}-notes.md",
                                 "echo hi > notes.md"], queue=True)
        self.assertEqual(self.run_hook("Edit", {"file_path": gate}, queue=True), 0)  # an older script sets no folder


if __name__ == "__main__":
    unittest.main()
