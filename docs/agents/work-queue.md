# Work queue

The merge and autonomy policy of this repo, and the settings of the script that works its
tickets. The file is a protected path: a PR that changes it never merges itself.

The script is `run_queue.py` in the user's `work-queue` skills folder, started by the user in
a herdr pane. It gives each ticket a fresh session running `/mattpocock-skills:implement`, a
second fresh session for the gate review, and does the merging itself. Agents never merge.

## Merge policy

There is no human merge gate. A PR merges itself only when all three hold:

1. **The gate review passes.** A fresh session, which didn't write the code, follows
   `gate.md` beside the script: every acceptance criterion of the ticket is met, no rule
   documented in `CODING_STANDARDS.md` or `CLAUDE.md` is broken, the new tests fail on
   `origin/main`, the full suite passes, the behaviour is checked live, and nothing outside
   the diff breaks. A finding fails the PR only when it shows up in the ticket's own case, in
   something a real board or user does today, or in a documented rule. Markup no live board
   has is noted, never gating.
2. **The protected-path check passes** (`protected_paths.py --pr <n>`, reading the blocks
   below). A renamed test passes it only when the gate review listed the rename: one new test
   in the PR still checks everything the old one did, apart from what the ticket's criteria
   change or remove.
3. **CI is green.** GitHub enforces this: branch protection on `main` requires the check
   below, with "Do not allow bypassing" (`enforce_admins`) on.

The script then enables auto-merge for the exact commit that was reviewed.

**When the gate review fails**, the session that wrote the PR gets one fix round, then a
fresh re-review of the earlier findings, the new commits and the full suite. The PR and its
issue get `ready-for-human` and a brief when:

- the second gate review fails too,
- a finding needs a decision only the user can make, or
- the protected-path check fails, which never gets a fix round.

Each time the user sends a ticket back, it gets one new fix round.

The repo's `.claude/hooks/guardrails.py` blocks the moves that would get round this:
force-push, pushing to `main`, `reset --hard`, `branch -D`, `gh pr merge --admin`,
`gh repo edit`, and `gh api` writes to branch protection, rulesets or the repo's settings.
In a session the script started, it also blocks merging by any route.

## Labels

- `ready-for-agent`: the queue. `work-queue` takes the lowest number first, skipping blocked
  tickets and parent specs (an issue with sub-issues: its children are the work).
  `work-queue 175 174` works only those tickets, in that order. They need the label too, and
  if any of them can't be worked, nothing starts.
- `needs-triage`: anything an agent finds outside its ticket. An agent never labels its own
  find `ready-for-agent`.
- `needs-info`: a question only the user can answer. The queue moves on.
- `ready-for-human`: every other ticket or PR handed to the user.

## Settings

Every ticket and every gate review runs on `model`. No new ticket starts at `stop-at` percent
or more of the 5-hour window; a ticket in progress runs to the end.

```queue-settings
model: opus
ci-check: unittest
test-command: python3 -m unittest discover -s tests
stop-at: 85
```

## Protected paths

A PR touching any of these, deleting or skipping a test, or adding a runtime dependency
goes to `ready-for-human` and never merges itself. A test rename the gate review confirmed
(rule 2 above) doesn't count as deleting a test.

```protected-paths
CODING_STANDARDS.md
tests/test_standards.py
.github/workflows/*
docs/agents/work-queue.md
.claude/settings.json
.claude/hooks/*
```

```test-paths
tests/*
```

```allowed-imports
requests urllib3
```

Local-only files that no PR diff can see (`CLAUDE.md` and the memory folder under
`~/.claude/projects`) are guarded by the hook instead: a session the script started can't
edit them, Claude Code's settings, or the hook itself. For `Bash` that guard is best effort.
