#!/usr/bin/env python3
"""PreToolUse guard for agent sessions in this repo (adapted from mattpocock/skills'
git-guardrails-claude-code, MIT).

Always blocks, in Bash: force-pushes, pushes to `main` (named, or a bare push while on
it), `git reset --hard`, `git branch -D`, `gh pr merge --admin`, `gh repo edit`, and
`gh api` calls that write to branch protection or rulesets. The agent's `gh` token is
the owner's, so without this it could merge past CI or loosen the protection.

While the work-queue dispatcher runs (`.git/work-queue.active` holds this session's
id), also blocks edits to files no PR diff can guard: `CLAUDE.md`, the memory folders
under ~/.claude/projects, Claude Code settings and hooks, and the marker itself. For
Bash this is best effort: a command that names one of those paths and writes.

Exit 2 blocks the call and shows stderr to the agent; exit 0 lets it through.
"""
import json
import os
import re
import shlex
import subprocess
import sys

PROTECTED_BRANCH = "main"
WRITE_OPS = re.compile(r">|\bsed\s+-i|\btee\b|\bmv\b|\bcp\b|\brm\b|\btruncate\b|\bperl\s+-i|\bln\b|\bdd\b|\bchmod\b")
SEGMENT_SPLIT = re.compile(r"&&|\|\||[;|\n&]")
GIT_OPTS_WITH_VALUE = {"-C", "-c", "--git-dir", "--work-tree", "--namespace"}


def block(reason):
    print(f"BLOCKED by .claude/hooks/guardrails.py: {reason}. "
          "This repo's merge policy (docs/agents/work-queue.md) does not allow it.", file=sys.stderr)
    sys.exit(2)


def words(segment):
    try:
        toks = shlex.split(segment)
    except ValueError:
        toks = segment.split()
    while toks and (re.match(r"^\w+=", toks[0]) or toks[0] in {"command", "env", "sudo", "time", "nice"}):
        toks.pop(0)
    return toks


def git_subcommand(toks):
    """(subcommand, args, -C dir or None) for a git invocation, skipping global options."""
    i, cdir = 1, None
    while i < len(toks) and toks[i].startswith("-"):
        if toks[i] in GIT_OPTS_WITH_VALUE:
            if toks[i] == "-C" and i + 1 < len(toks):
                cdir = toks[i + 1]
            i += 2
        else:
            i += 1
    if i >= len(toks):
        return None, [], cdir
    return toks[i], toks[i + 1:], cdir


def current_branch(cdir):
    try:
        return subprocess.run(["git", "symbolic-ref", "--short", "-q", "HEAD"], cwd=cdir or None,
                              capture_output=True, text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def check_push(args, cdir):
    opts = [a for a in args if a.startswith("-")]
    positional = [a for a in args if not a.startswith("-")]
    for o in opts:
        if o in {"-f", "--force", "--mirror", "--all"} or o.startswith("--force") or (
                re.match(r"^-[a-zA-Z]+$", o) and "f" in o):
            block(f"git push {o}")
    refspecs = positional[1:]
    for ref in refspecs:
        if ref.startswith("+"):
            block(f"force refspec {ref}")
        dst = ref.split(":")[-1]
        if dst in {"HEAD", "@"}:
            dst = current_branch(cdir)
        if dst in {PROTECTED_BRANCH, f"refs/heads/{PROTECTED_BRANCH}"}:
            block(f"push to {PROTECTED_BRANCH}")
    if not refspecs and current_branch(cdir) == PROTECTED_BRANCH:
        block(f"bare git push while on {PROTECTED_BRANCH}")


def check_git(toks):
    sub, args, cdir = git_subcommand(toks)
    if sub == "push":
        check_push(args, cdir)
    elif sub == "reset" and "--hard" in args:
        block("git reset --hard")
    elif sub == "branch":
        short = [a for a in args if re.match(r"^-[a-zA-Z]+$", a)]
        if any("D" in a for a in short) or ("--delete" in args and ("--force" in args or any("f" in a for a in short))):
            block("git branch -D")


def check_gh(toks):
    args = toks[1:]
    if args[:2] == ["pr", "merge"] and "--admin" in args:
        block("gh pr merge --admin")
    if args[:2] == ["repo", "edit"]:
        block("gh repo edit")
    if args[:1] == ["api"] and any(re.search(r"protection|rulesets", a) for a in args):
        method = "GET"
        for i, a in enumerate(args):
            if a in {"-X", "--method"} and i + 1 < len(args):
                method = args[i + 1].upper()
            elif a.startswith("--method="):
                method = a.split("=", 1)[1].upper()
            elif a.startswith("-X") and len(a) > 2:
                method = a[2:].upper()
        writes_fields = any(a in {"-f", "-F", "--field", "--raw-field", "--input"} or
                            re.match(r"^(-[fF].|--field=|--raw-field=|--input=)", a) for a in args)
        if method != "GET" or writes_fields:
            block("gh api write to branch protection or rulesets")


def check_bash(command):
    for segment in SEGMENT_SPLIT.split(command):
        toks = words(segment.strip())
        if not toks:
            continue
        name = os.path.basename(toks[0])
        if name == "git":
            check_git(toks)
        elif name == "gh":
            check_gh(toks)


def guarded_paths(project):
    home = os.path.expanduser("~")
    return [
        re.compile(r"(^|/)CLAUDE\.md$"),
        re.compile(re.escape(os.path.join(home, ".claude", "projects")) + r"/[^/]+/memory(/|$)"),
        re.compile(r"(^|/)\.claude/settings(\.local)?\.json$"),
        re.compile(r"(^|/)\.claude/hooks(/|$)"),
        re.compile(re.escape(os.path.join(project, ".git", "work-queue.active")) + "$"),
    ]


def queue_active(project, session_id):
    try:
        with open(os.path.join(project, ".git", "work-queue.active"), encoding="utf-8") as fh:
            return bool(session_id) and fh.read().strip() == session_id
    except OSError:
        return False


def check_local_only(tool, tool_input, project):
    patterns = guarded_paths(project)
    if tool in {"Edit", "Write", "MultiEdit", "NotebookEdit"}:
        path = tool_input.get("file_path") or tool_input.get("notebook_path") or ""
        full = os.path.abspath(os.path.join(project, os.path.expanduser(path)))
        if any(p.search(full) for p in patterns):
            block(f"edit to local-only file {path} while work-queue runs")
    elif tool == "Bash":
        command = tool_input.get("command", "")
        expanded = command.replace("~", os.path.expanduser("~")).replace("$HOME", os.path.expanduser("~"))
        names = [t for t in re.split(r"[\s'\"=<>|;&()]+", expanded) if t]
        named = any(p.search(os.path.abspath(os.path.join(project, n))) for n in names for p in patterns)
        if named and WRITE_OPS.search(command):
            block("command writes a local-only file while work-queue runs")


def main():
    try:
        data = json.load(sys.stdin)
    except ValueError:
        return 0
    tool = data.get("tool_name", "")
    tool_input = data.get("tool_input") or {}
    project = os.environ.get("CLAUDE_PROJECT_DIR") or data.get("cwd") or os.getcwd()
    if tool == "Bash":
        check_bash(tool_input.get("command", ""))
    if queue_active(project, data.get("session_id", "")):
        check_local_only(tool, tool_input, project)
    return 0


if __name__ == "__main__":
    sys.exit(main())
