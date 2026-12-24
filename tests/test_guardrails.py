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


class HookTestCase(unittest.TestCase):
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


class GuardTest(HookTestCase):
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
            "cat > n.md <<'E'\nIt's done\nE\ngit push --force",
            "cat > n.md <<'E'\nIt's what's done\nand isn't\nE\ngit push --force && echo 'ok'",
            "bash <<'E'\ngit push --force\nE",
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


class QueueFilesTest(HookTestCase):
    """What a queue session loads from disk, outside the repo, is off limits to it."""

    def setUp(self):
        super().setUp()
        self.home = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.home)
        self.skills = os.path.join(self.home, "code", "skills")
        for folder in ("work-queue", "prove-it-works", ".git"):
            os.makedirs(os.path.join(self.skills, folder))
        self.elsewhere = os.path.join(self.home, "elsewhere", "teach")
        for folder in (self.elsewhere, os.path.join(self.home, ".claude", "skills"), os.path.join(self.home, "notes")):
            os.makedirs(folder)
        os.symlink(self.elsewhere, os.path.join(self.home, ".claude", "skills", "teach"))
        env = mock.patch.dict(os.environ, HOME=self.home, WORK_QUEUE_DIR=os.path.join(self.skills, "work-queue"))
        env.start()
        self.addCleanup(env.stop)

    def test_edits_are_blocked_only_in_a_queue_session(self):
        for path in (f"{self.skills}/prove-it-works/SKILL.md", f"{self.skills}/.git/config",
                     "~/.claude/skills/teach/SKILL.md", f"{self.elsewhere}/SKILL.md", "~/.claude/CLAUDE.md",
                     "~/.claude/plugins/cache/x/skills/implement/SKILL.md", "~/.claude/statusline-command.sh"):
            with self.subTest(path):
                tool_input = {"file_path": os.path.expanduser(path)}
                self.assertEqual(self.run_hook("Edit", tool_input, queue=True), 2)
                self.assertEqual(self.run_hook("Edit", tool_input), 0)
        self.assertEqual(self.run_hook("Edit", {"file_path": f"{self.home}/notes/a.md"}, queue=True), 0)

    def test_bash_writes_are_blocked(self):
        writes = [
            f"echo x >> {self.skills}/prove-it-works/SKILL.md",
            "rm -rf ~/.claude/plugins",
            "touch ~/.claude/x",
            f"rm -rf {self.home}/code",
            f"cd {self.skills} && sed -i s/a/b/ prove-it-works/SKILL.md",
            "cd ~/code/skills/prove-it-works; echo x > SKILL.md",
            f"git -C {self.skills} checkout other",
            f"cd {self.skills}; git pull",
            f"cd {self.skills} && git commit -am x",
            f"python3 -c 'open(\"{self.skills}/prove-it-works/SKILL.md\", \"w\")'",
        ]
        self.assert_blocked(writes, queue=True)
        self.assert_allowed(writes)

    def test_reading_them_and_writing_elsewhere_is_allowed(self):
        self.assert_allowed([
            f"cat {self.skills}/prove-it-works/SKILL.md ~/.claude/settings.json",
            f"cp {self.skills}/prove-it-works/SKILL.md /tmp/x",
            f"git -C {self.skills} log -1",
            f"cd {self.skills} && git status -s && git diff",
            "ls ~/.claude/skills 2>/dev/null",
            f"cd {self.skills}; cd {self.project}; git commit -m x; echo x > notes.md",
            "git checkout -b fix/x && git commit -am x",
            "echo x > ~/notes/a.md",
        ], queue=True)


class AttributionTest(HookTestCase):
    TRAILER = "Co-Authored-By: Claude Opus 5.6 <noreply@anthropic.com>"
    FOOTER = "\U0001f916 Generated with [Claude Code](https://claude.com/claude-code)"

    def write(self, name, text):
        path = os.path.join(self.project, name)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return path

    def test_blocks_attribution_written_in_the_command(self):
        commands = [
            f'git commit -qam "Fix it (#1)\n\n{self.TRAILER}" && git push -q',
            f"git commit -m 'Fix it' --trailer '{self.TRAILER}'",
            f"git commit -m 'Fix it' --trailer 'Co-authored-by=Claude <noreply@anthropic.com>'",
            f"git -C . commit -F - <<'E'\nIt's fixed\n\n{self.TRAILER}\nE",
            f"bash -c 'git commit -m \"{self.TRAILER}\"'",
            f"S=/tmp/x\ncat > $S/pr.md <<'E'\nIt's fixed\n\n{self.FOOTER}\nE\ngh pr create --body-file $S/pr.md",
            f"cat > pr.md <<'E'\nIt's what's fixed, isn't it\n{self.FOOTER}\nE\ngh pr create -F pr.md | tail -1 && echo 'ok'",
            f"gh pr edit 12 --body '{self.FOOTER}'",
            f"gh pr merge 12 --squash --body '{self.TRAILER}'",
            f"gh api -X PATCH repos/o/r/pulls/12 -f body='{self.FOOTER}'",
        ]
        self.assert_blocked(commands)
        self.assert_blocked(commands, queue=True)

    def test_blocks_attribution_in_a_message_file_written_earlier(self):
        bad = self.write("bad.md", f"Summary\n\n{self.FOOTER}\n")
        self.write("bad msg.txt", f"Fix it\n\n{self.TRAILER}\n")
        self.assert_blocked([
            f"gh pr create --title x --body-file {bad}",
            "gh pr create --title x --body-file=bad.md",
            "gh pr edit 12 -F bad.md",
            f'S={self.project}; gh pr create --body-file "$S/bad.md"',
            f"S='{self.project}'\ngh pr create --body-file ${{S}}/bad.md",
            "git commit -F 'bad msg.txt'",
            "git commit -aF 'bad msg.txt'",
            "git commit --file='bad msg.txt'",
        ])

    def test_allows_commits_and_prs_without_claude_attribution(self):
        self.write("good.md", "Blocks the Co-Authored-By trailer in commits.\n")
        self.assert_allowed([
            "git commit -m 'Fix it (#1)'",
            "git commit -m 'Fix it\n\nCo-Authored-By: Ann Lee <ann@example.com>'",
            "git commit -m 'Guard hook: block Co-Authored-By lines and Generated with Claude Code'",
            "gh pr create --body-file good.md",
            "gh pr create --body-file missing.md",
            "gh pr create --body-file",
            f"git log --grep '{self.TRAILER}'",
            f"grep -rn '{self.FOOTER}' .",
            f"gh issue create --body '{self.FOOTER}'",
        ])

    def test_the_message_says_what_to_do(self):
        err = io.StringIO()
        payload = {"tool_name": "Bash", "tool_input": {"command": f"git commit -m '{self.TRAILER}'"},
                   "cwd": self.project}
        with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))), contextlib.redirect_stderr(err):
            self.assertEqual(guardrails.main(), 2)
        self.assertIn("without the attribution line", err.getvalue())
        self.assertNotIn("merge policy", err.getvalue())


if __name__ == "__main__":
    unittest.main()
