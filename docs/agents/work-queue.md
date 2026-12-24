# Work queue

Settings for the `work-queue` dispatcher (run as `/loop /work-queue`), and the home of this
repo's merge and autonomy policy. The file is a protected path: a PR that changes it never
merges itself.

## Merge policy

There is no human merge gate. A PR merges itself only when all three hold:

1. **The gate review passes.** An Opus subagent runs `mattpocock-skills:code-review` on the
   PR branch with fixed point `origin/main`, whoever wrote the code. It passes when:
   - the Standards axis reports no violation of a rule documented in `CODING_STANDARDS.md`
     or `CLAUDE.md` (baseline smells are judgement calls and don't fail it), and
   - the Spec axis reports every acceptance criterion of the ticket met: nothing missing,
     partial or implemented wrong.
2. **The protected-path check passes** (`protected_paths.py --pr <n>` from the
   `work-queue` skill, reading the blocks below).
3. **CI is green.** GitHub enforces this: branch protection on `main` requires the check
   below, with "Do not allow bypassing" (`enforce_admins`) on.

The dispatcher enables auto-merge (`gh pr merge <n> --auto --squash`) only after 1 and 2
pass, and never when a PR opens.

**When the gate review fails**, the ticket gets one fix round: a worker fixes the review's
gating findings on the same PR, then a fresh gate review runs. The PR and its issue get
`ready-for-human` and a brief when:

- the second gate review fails too,
- a finding needs a decision only the user can make, or
- the protected-path check fails, which never gets a fix round.

Each time the user sends a ticket back, it gets one new fix round.

The repo's `.claude/hooks/guardrails.py` blocks the moves that would get round this:
force-push, pushing to `main`, `reset --hard`, `branch -D`, `gh pr merge --admin`,
`gh repo edit`, and `gh api` writes to branch protection, rulesets or the repo's settings.
It can't tell a merge the gate approved from one it didn't, so a plain `gh pr merge` stays
the dispatcher's discipline, with CI still enforced by GitHub.

## Labels

- `ready-for-agent`: the queue. Lowest number first, skipping blocked tickets and parent
  specs (an issue with sub-issues: its children are the work).
- `needs-triage`: anything an agent finds outside its ticket. An agent never labels its own
  find `ready-for-agent`.
- `needs-info`: escalation that needs an answer from the user.
- `ready-for-human`: any other escalation, and every PR the gate hands to the user.
- `model:opus`: send this ticket to Opus whatever the routing rules say.

## CI

Required check: `unittest`.

## Model routing

- **Sonnet**: pattern work. A fix to one adapter with a clear reproduction, or work that
  follows a shape an earlier PR set (as #165–#172 did).
- **Opus**: specs, new shared modules, refactors across adapters, new adapters (like #114,
  #107, #55), any ticket labelled `model:opus`, and any ticket that escalated before.
- **Escalate to Opus** after two red CI runs, or when important review findings survive
  one fix round. Opus resumes from the last pushed checkpoint. When Opus escalates too,
  the ticket goes to `ready-for-human`.
- **Gate fix round:** the model that wrote the PR, or Opus when a finding calls for a
  different design. A failed gate review alone isn't an escalation, for routing or for the
  trial.
- **Haiku** for lookups, such as reading a ticket to route it.
- **Trial:** after the fifth Sonnet ticket, report how many escalated. If more than two
  did, route everything to Opus and say so in the report.

## Usage

Start no new ticket at 85% or more of the 5-hour window. A ticket in progress runs to the
end.

## Protected paths

A PR touching any of these, deleting or skipping a test, or adding a runtime dependency
goes to `ready-for-human` and never merges itself.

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
`~/.claude/projects`) are guarded by the hook instead: while the dispatcher runs, its
session can't edit them, Claude Code's settings, or the hook itself. For `Bash` that guard
is best effort.
