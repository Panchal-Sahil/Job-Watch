"""Which failing or incomplete boards are new since the last run, and which are repeats.

compare() is the one entry point. It does no I/O: main() loads and saves the history.

The history maps a board (see _key) to the streaks it is in, and holds only boards in one:

    {"Acme | icims | https://...": {"failing_since": "2026-12-17",
                                    "long_reported": true,
                                    "incomplete_since": "2026-12-20"}}

`long_reported` is set once the board was reported as failing for LONG_DAYS. A failed fetch says
nothing about completeness, so a board can be in both streaks.
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date

LONG_DAYS = 14


@dataclass
class Changes:
    """One run's failing and incomplete boards, against the history before it."""
    newly_failed: list   # [(board name, error)], sorted
    still_failing: list  # [(ATS type, count, earliest failure date)], biggest count first
    long_failing: list   # names of boards to report as failing LONG_DAYS or more, sorted
    newly_short: list    # [(board name, Shortfall)], sorted by name
    still_short: int     # how many were incomplete last time too


def _key(board):
    """What identifies a board: a name alone can belong to two (one per ATS, say)."""
    url = board.get("url", "")
    return " | ".join((board.get("name", url), board.get("type", "workday"), url))


def _one_per_board(results):
    """{key: (board, result)}. config.json can list a board twice; its best fetch counts,
    since one that worked shows the board works."""
    def rank(result):
        return 2 if result.error else 1 if result.shortfall else 0

    best = {}
    for board, result in results:
        key = _key(board)
        if key not in best or rank(result) < rank(best[key][1]):
            best[key] = (board, result)
    return best


def compare(results, history, boards, today, *, raw=False):
    """Return (Changes, the history to save) for one run. Neither input is changed.

    `results` is fetch_boards' [(board, BoardResult)]; boards it doesn't cover keep their
    history. `boards` is the whole config's list, before --board or --type: a board that
    isn't in it is dropped. A `raw` run is a read-only look, so it hands `history` back
    as it was, and leaves naming a long outage to the next run that is recorded.
    """
    known = {_key(b) for b in boards}
    after = {key: dict(entry) for key, entry in history.items() if key in known}
    newly_failed, long_failing, newly_short, still_short = [], [], [], 0
    since_by_type = defaultdict(list)

    for key, (board, result) in _one_per_board(results).items():
        entry = after.pop(key, {})
        if result.error:
            if "failing_since" in entry:
                since = date.fromisoformat(entry["failing_since"])
                since_by_type[board.get("type", "workday")].append(since)
                if (today - since).days >= LONG_DAYS and not entry.get("long_reported"):
                    entry["long_reported"] = True
                    long_failing.append(result.name)
            else:
                entry["failing_since"] = today.isoformat()
                newly_failed.append((result.name, result.error))
        else:
            entry.pop("failing_since", None)
            entry.pop("long_reported", None)
            if not result.shortfall:
                entry.pop("incomplete_since", None)
            elif "incomplete_since" in entry:
                still_short += 1
            else:
                entry["incomplete_since"] = today.isoformat()
                newly_short.append((result.name, result.shortfall))
        if entry:
            after[key] = entry

    still_failing = sorted(((kind, len(dates), min(dates))
                            for kind, dates in since_by_type.items()),
                           key=lambda row: (-row[1], row[0]))
    changes = Changes(newly_failed=sorted(newly_failed), still_failing=still_failing,
                      long_failing=[] if raw else sorted(long_failing),
                      newly_short=sorted(newly_short, key=lambda s: s[0]),
                      still_short=still_short)
    return changes, history if raw else after
