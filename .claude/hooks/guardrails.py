#!/usr/bin/env python3
"""PreToolUse guard for agent sessions in this repo (adapted from mattpocock/skills'
git-guardrails-claude-code, MIT).

Always blocks, in Bash: force-pushes, pushes to `main` (named, or a bare push while on
it), `git reset --hard`, `git branch -D`, `gh pr merge --admin`, `gh repo edit`, and
`gh api` writes to branch protection, rulesets or the repo's own settings. The agent's
`gh` token is the owner's, so without this it could merge past CI or loosen protection.
Commands inside `bash -c`, `sh -c` and `eval` are checked too.

Also blocks a commit or a pull request that credits Claude (a `Co-Authored-By` trailer or
the "Generated with" footer), in the command itself or in the message file it names. Claude
Code's `attribution` setting only stops asking for those lines; Claude can still add them.

In a session the work queue started (`WORK_QUEUE=1` in its environment), also blocks
merging, which is the queue script's job, and writes to files no PR diff can guard:
`CLAUDE.md`, the repo's Claude Code settings and hooks, everything in ~/.claude (memory,
skills, plugins, settings), the folders its skills link to, and the whole repo the queue's
script is in (found from `WORK_QUEUE_DIR`, set by the script). For Bash the file guard is
best effort: a redirect into one of those paths, a file command (rm, mv, cp, tee, sed -i,
...) naming one, a git command that changes a repo there, or an inline interpreter script
naming one. A `cd` earlier in the command is followed.

Exit 2 blocks the call and shows stderr to the agent; exit 0 lets it through.
"""
import json
import os
import re
import shlex
import subprocess
import sys

PROTECTED_BRANCH = "main"
OPERATORS = {";", "&&", "||", "|", "&", "|&", "(", ")"}
SHELLS = {"bash", "sh", "zsh", "dash"}
PREFIXES = {"command", "env", "sudo", "time", "nice", "nohup"}
GIT_OPTS_WITH_VALUE = {"-C", "-c", "--git-dir", "--work-tree"}
FILE_WRITERS = {"rm", "mv", "cp", "tee", "truncate", "ln", "chmod", "dd", "install", "rsync",
                "touch", "unlink", "rmdir"}
GIT_READERS = {None, "status", "log", "show", "diff", "blame", "grep", "ls-files", "ls-tree", "rev-parse", "rev-list",
               "cat-file", "describe", "merge-base", "shortlog"}
INTERPRETERS = {"python", "python3", "node", "perl", "ruby"}
# "Name" or "Name <email>" after the trailer's colon ("=" in `--trailer`), and the footer's link.
ATTRIBUTION = re.compile(r"co-authored-by\s*[:=]\s*(claude\b|[^\n]*@anthropic\.com)|generated with \[claude code\]", re.I)
HEREDOC = re.compile(r"""(<<-?[ \t]*(['"]?)([\w.-]+)\2[^\n]*\n).*?^[ \t]*\3[ \t]*$""", re.S | re.M)
EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}


def tokens(command):
    """Shell words and operators, quote-aware, comments dropped."""
    lex = shlex.shlex(command.replace("\n", " ; "), posix=True, punctuation_chars=True)
    lex.whitespace_split = True
    try:
        return list(lex)
    except ValueError:
        return command.split()


def readings(command):
    """The command, and the command without its heredoc bodies when it has any. Apostrophes in
    a body look like quotes and can hide what follows it; the body itself may be a script."""
    bare = HEREDOC.sub(r"\1", command)
    return [command] if bare == command else [command, bare]


def segments(command):
    """Each simple command as a word list, with env assignments and prefixes removed."""
    seg = []
    for tok in tokens(command) + [";"]:
        if tok in OPERATORS:
            while seg and (re.match(r"^\w+=", seg[0]) or seg[0] in PREFIXES):
                seg.pop(0)
            if seg:
                yield seg
            seg = []
        else:
            seg.append(tok)


def short_flags(args):
    """Letters of every short-option cluster: ['-d', '-f'] and ['-df'] both give 'df'."""
    return "".join(a[1:] for a in args if re.match(r"^-[a-zA-Z]+$", a))


def git_subcommand(words):
    """(subcommand, args, -C dir or None), skipping git's global options."""
    i, cdir = 1, None
    while i < len(words) and words[i].startswith("-"):
        if words[i] in GIT_OPTS_WITH_VALUE:
            if words[i] == "-C" and i + 1 < len(words):
                cdir = words[i + 1]
            i += 2
        else:
            i += 1
    return (words[i] if i < len(words) else None), words[i + 1:], cdir


def current_branch(cdir):
    try:
        return subprocess.run(["git", "symbolic-ref", "--short", "-q", "HEAD"], cwd=cdir or None,
                              capture_output=True, text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def push_problem(args, branch):
    opts = [a for a in args if a.startswith("-")]
    for o in opts:
        if o in {"--mirror", "--all"} or o.startswith("--force"):
            return f"git push {o}"
    if "f" in short_flags(opts):
        return "git push -f"
    refspecs = [a for a in args if not a.startswith("-")][1:]
    for ref in refspecs:
        if ref.startswith("+"):
            return f"force refspec {ref}"
        dst = ref.split(":")[-1]
        if dst in {"HEAD", "@"}:
            dst = branch()
        if dst in {PROTECTED_BRANCH, f"refs/heads/{PROTECTED_BRANCH}"}:
            return f"push to {PROTECTED_BRANCH}"
    if not refspecs and branch() == PROTECTED_BRANCH:
        return f"bare git push while on {PROTECTED_BRANCH}"
    return None


def gh_problem(args):
    if args[:2] == ["pr", "merge"] and "--admin" in args:
        return "gh pr merge --admin"
    if args[:2] == ["repo", "edit"]:
        return "gh repo edit"
    if args[:1] != ["api"]:
        return None
    method = "GET"
    for i, a in enumerate(args):
        if a in {"-X", "--method"} and i + 1 < len(args):
            method = args[i + 1].upper()
        elif a.startswith("--method="):
            method = a.split("=", 1)[1].upper()
        elif re.match(r"^-X\w", a):
            method = a[2:].upper()
    has_fields = any(re.match(r"^(-[fF]|--field|--raw-field|--input)", a) for a in args)
    endpoint = next((a for a in args[1:] if a == "graphql" or re.match(r"^/?(repos|orgs|users?)/", a)), "")
    sensitive = any(re.search(r"protection|ruleset", a, re.I) for a in args)
    if endpoint == "graphql":
        if sensitive and any(re.search(r"\bmutation\b", a) for a in args):
            return "gh api graphql mutation on branch protection or rulesets"
        return None
    writes = method != "GET" or has_fields
    if writes and sensitive:
        return "gh api write to branch protection or rulesets"
    if writes and re.match(r"^/?repos/[^/]+/[^/]+/?$", endpoint):
        return "gh api write to the repo's settings"
    return None


def merge_problem(args):
    """A gh command that merges a PR or turns on auto-merge, by any route."""
    if args[:2] == ["pr", "merge"]:
        return "gh pr merge from a work-queue session"
    if args[:1] == ["api"] and any(
            re.search(r"pulls/[^/]+/merge\b|mergePullRequest|enablePullRequestAutoMerge|/merges\b", a) for a in args):
        return "gh api merge from a work-queue session"
    return None


def bash_problem(command, depth=0):
    """The first forbidden git/gh action in a Bash command, or None."""
    branch_after_checkout = None
    for words in segments(command):
        name = os.path.basename(words[0])
        if depth < 3 and name in SHELLS and "-c" in words[1:-1]:
            inner = words[words.index("-c") + 1]
            problem = bash_problem(inner, depth + 1)
        elif depth < 3 and name == "eval":
            problem = bash_problem(" ".join(words[1:]), depth + 1)
        elif name == "git":
            sub, args, cdir = git_subcommand(words)
            branch = (lambda: branch_after_checkout) if branch_after_checkout else (lambda: current_branch(cdir))
            problem = None
            if sub in {"checkout", "switch"}:
                targets = [a for a in args if not a.startswith("-")]
                if targets and "--" not in args:
                    branch_after_checkout = targets[0]
            elif sub == "push":
                problem = push_problem(args, branch)
            elif sub == "reset" and "--hard" in args:
                problem = "git reset --hard"
            elif sub == "branch":
                flags = short_flags(args)
                deleting = "d" in flags or "--delete" in args
                forcing = "f" in flags or "--force" in args
                if "D" in flags or (deleting and forcing):
                    problem = "git branch -D"
        elif name == "gh":
            problem = gh_problem(words[1:]) or (merge_problem(words[1:]) if queue_session() else None)
        else:
            problem = None
        if problem:
            return problem
    return None


def unwrapped(command, depth=0):
    """Every simple command, with those inside `bash -c`, `sh -c` and `eval` in place of the wrapper."""
    for words in segments(command):
        name = os.path.basename(words[0])
        if depth < 3 and name in SHELLS and "-c" in words[1:-1]:
            yield from unwrapped(words[words.index("-c") + 1], depth + 1)
        elif depth < 3 and name == "eval":
            yield from unwrapped(" ".join(words[1:]), depth + 1)
        else:
            yield words


def writes_message(words):
    """True for a command that writes a commit message or a pull request's description."""
    name = os.path.basename(words[0])
    if name == "git":
        return git_subcommand(words)[0] in {"commit", "merge"}
    if name != "gh":
        return False
    return (words[1:2] == ["pr"] and words[2:3] in (["create"], ["edit"], ["merge"])) or (
        words[1:2] == ["api"] and any(re.search(r"/pulls\b", w) for w in words))


def message_files(words):
    """The files a commit or `gh pr` command takes its text from."""
    for i, word in enumerate(words):
        if word.startswith(("--file=", "--body-file=")):
            yield word.split("=", 1)[1]
        elif (word in {"--file", "--body-file"} or re.match(r"^-[a-zA-Z]*F$", word)) and i + 1 < len(words):
            yield words[i + 1]


def attribution_problem(command, project):
    """Does this command credit Claude in a commit or pull request? A file it names is read as
    it is now: text the same command writes to that file is in the command."""
    writers = [words for text in readings(command) for words in unwrapped(text) if writes_message(words)]
    if not writers:
        return None
    if ATTRIBUTION.search(command):
        return "the command holds a Claude attribution line"
    # A shell variable doesn't outlive its command, so any that names a file is set in this one.
    values = {name: value.strip("'\"") for name, value in
              re.findall(r"""(?:^|[\s;&(])(\w+)=('[^']*'|"[^"]*"|[^\s;&|]+)""", command)}
    for words in writers:
        for name in message_files(words):
            path = re.sub(r"\$\{?(\w+)\}?", lambda m: values.get(m[1], os.environ.get(m[1], m[0])), name.strip("'\""))
            try:
                with open(resolve(path, project), encoding="utf-8", errors="replace") as fh:
                    if ATTRIBUTION.search(fh.read()):
                        return f"{path} holds a Claude attribution line"
            except OSError:
                continue
    return None


def queue_dir():
    return os.environ.get("WORK_QUEUE_DIR", "")


def guarded_roots():
    """The folders outside this repo that a queue session's instructions and tools come from."""
    claude = os.path.expanduser("~/.claude")
    roots = {claude}
    try:
        roots.update(entry.path for entry in os.scandir(os.path.join(claude, "skills")))
    except OSError:
        pass
    if queue_dir():
        repo = os.path.realpath(queue_dir())
        while not os.path.exists(os.path.join(repo, ".git")) and os.path.dirname(repo) != repo:
            repo = os.path.dirname(repo)
        roots.update({queue_dir(), repo} if os.path.dirname(repo) != repo else {queue_dir()})
    return {os.path.realpath(root) for root in roots}


def guarded(path):
    """True when an absolute path is one only this hook can protect."""
    real = os.path.realpath(path)
    for root in guarded_roots():
        # The last case: moving or deleting a folder above it.
        if real == root or real.startswith(root + os.sep) or root.startswith(real.rstrip(os.sep) + os.sep):
            return True
    return any(re.search(p, path) for p in (
        r"(^|/)CLAUDE\.md$",
        r"(^|/)\.claude/settings(\.local)?\.json$",
        r"(^|/)\.claude/hooks(/|$)",
    ))


def resolve(word, project):
    word = os.path.expanduser(word.replace("$HOME", "~"))
    return os.path.abspath(os.path.join(project, word))


def local_write_problem(command, project):
    """Best effort: does this Bash command write a guarded file?"""
    for words in segments(command):
        targets = [words[i + 1] for i, w in enumerate(words[:-1])
                   if w.startswith(">") and not w.startswith(">&")]
        name = os.path.basename(words[0])
        if name == "cd":
            project = resolve(words[1] if len(words) > 1 else "~", project)
        elif name == "git":
            sub, _, cdir = git_subcommand(words)
            if sub not in GIT_READERS:
                targets.append(cdir or ".")
        elif name in FILE_WRITERS:
            named = [w for w in words[1:] if not w.startswith("-")]
            targets += named[-1:] if name in {"cp", "ln", "install", "rsync"} else named
        elif name == "sed" and any(w.startswith("-i") or w == "--in-place" for w in words):
            targets += words[1:]
        elif name == "perl" and "i" in short_flags(words[1:]):
            targets += words[1:]
        elif name in INTERPRETERS and {"-c", "-e"} & set(words):
            inline = " ".join(words)
            targets += re.findall(r"[\w~$./-]*(?:CLAUDE\.md|memory/[\w./-]*|\.claude/[\w./-]+)", inline)
            targets += [root for root in guarded_roots() if root in inline]
        elif name == "dd":
            targets += [w[3:] for w in words if w.startswith("of=")]
        for target in targets:
            if guarded(resolve(target, project)):
                return f"write to local-only file {target} from a work-queue session"
    return None


def queue_session():
    return os.environ.get("WORK_QUEUE") == "1"


def problem_for(data):
    tool = data.get("tool_name", "")
    tool_input = data.get("tool_input") or {}
    project = os.environ.get("CLAUDE_PROJECT_DIR") or data.get("cwd") or os.getcwd()
    if tool == "Bash":
        for text in readings(tool_input.get("command", "")):
            problem = bash_problem(text)
            if problem:
                return problem
    if not queue_session():
        return None
    if tool in EDIT_TOOLS:
        path = tool_input.get("file_path") or tool_input.get("notebook_path") or ""
        if guarded(resolve(path, project)):
            return f"edit to local-only file {path} from a work-queue session"
    elif tool == "Bash":
        for text in readings(tool_input.get("command", "")):
            problem = local_write_problem(text, project)
            if problem:
                return problem
    return None


def main():
    try:
        data = json.load(sys.stdin)
    except ValueError:
        return 0
    if data.get("tool_name") == "Bash":
        command = (data.get("tool_input") or {}).get("command", "")
        problem = attribution_problem(command, data.get("cwd") or os.getcwd())
        if problem:
            print(f"BLOCKED by .claude/hooks/guardrails.py: {problem}. The user wants none in commits or pull "
                  "requests: run it again without the attribution line.", file=sys.stderr)
            return 2
    problem = problem_for(data)
    if problem:
        print(f"BLOCKED by .claude/hooks/guardrails.py: {problem}. "
              "This repo's merge policy (docs/agents/work-queue.md) does not allow it.", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
