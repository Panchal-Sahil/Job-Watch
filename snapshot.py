#!/usr/bin/env python3
"""snapshot.py — record every board's per-job locations, then diff two recordings.

Proves an adapter change left other boards alone: snapshot before, change the
code, snapshot after, diff. Read-only: never writes seen.json or config.json.

    python3 snapshot.py --type successfactors [--board NAME] [-o before.json]
    python3 snapshot.py --diff before.json after.json [--examples N]
"""

import argparse
import json
import sys
from collections import Counter
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from pathlib import Path

import jobwatch
from adapters.record import is_blank
from runtime import run_cli, write_atomic

CONFIG_PATH = jobwatch.CONFIG_PATH
OUTPUT_DIR = jobwatch.HERE / "output" / "snapshot"


def _board_keys(boards):
    """A unique key per board of an exact-duplicate-free list, from the list alone
    (never from fetch order, so two snapshots of the same selection line up). The
    bare name when it's unique; then "name (type)"; then "name (url)"."""
    by_name = Counter(b.get("name", "?") for b in boards)
    by_type = Counter((b.get("name", "?"), b.get("type")) for b in boards)
    keys = []
    for b in boards:
        name = b.get("name", "?")
        if by_name[name] == 1:
            keys.append(name)
        elif by_type[(name, b.get("type"))] == 1:
            keys.append(f"{name} ({b.get('type')})")
        else:
            keys.append(f"{name} ({b.get('url')})")
    return keys


def _unique(boards):
    """Drop exact repeats (same name, type and url): config.json lists a few twice."""
    seen, out = set(), []
    for b in boards:
        ident = (b.get("name"), b.get("type"), b.get("url"))
        if ident not in seen:
            seen.add(ident)
            out.append(b)
    return out


def take_snapshot(boards, fetch, *, workers, on_board=None):
    """Fetch `boards` with jobwatch's scheduling and concurrency, and return
    {"boards": {key: {"type", "url", "error", "short", "jobs": {job id: location}}}}.
    `short` is the board's Shortfall as a dict, or None when it was read in full
    (every posting received and readable).

    `fetch` is make_fetcher's fetch_board; a board's error is recorded, not raised.
    `on_board` is passed through to jobwatch.fetch_boards(), with the key as the name.
    """
    boards = _unique(boards)
    key_of = {id(b): k for b, k in zip(boards, _board_keys(boards))}

    def keyed_fetch(board):
        # Report under the key, but hand the adapter the untouched board: it uses
        # board["name"] as each job's company.
        return replace(fetch(board), name=key_of[id(board)])

    out = {}
    for b, result in jobwatch.fetch_boards(boards, keyed_fetch, workers=workers,
                                           on_board=on_board):
        out[result.name] = {
            "type": b.get("type"), "url": b.get("url"), "error": result.error,
            "short": asdict(result.shortfall) if result.shortfall else None,
            "jobs": {} if result.error else {j["id"]: j["location"] for j in result.jobs}}
    return {"boards": out}


def _locations(board):
    """{job id: location} of a board's snapshot, or None when it's absent or failed.
    An older file can hold a null location, which is the same blank as ""."""
    if board is None or board["error"]:
        return None
    return {i: loc or "" for i, loc in board["jobs"].items()}


UNKNOWN = "unknown"  # a side whose file predates the "short" field


def _short(board):
    """A board snapshot's Shortfall, None when it was read in full (or is absent), or
    UNKNOWN when its file is older than the field."""
    if board is None:
        return None
    if "short" not in board:
        return UNKNOWN
    return board["short"] and jobwatch.Shortfall(**board["short"])


@dataclass
class BoardDiff:
    """One board across two snapshots. A side that failed to fetch has its error
    set and its counts None, and ids are only compared when both sides fetched."""
    key: str
    count_before: int = None
    count_after: int = None
    blank_before: int = None
    blank_after: int = None
    error_before: str = None
    error_after: str = None
    missing: str = None   # "before" / "after": the board is absent from that snapshot
    added: list = field(default_factory=list)     # ids only in after
    removed: list = field(default_factory=list)   # ids only in before
    changed: list = field(default_factory=list)   # [(id, old location, new location)]
    short_before: object = None   # Shortfall, None (read in full) or UNKNOWN
    short_after: object = None

    @property
    def unchanged(self):
        return not (self.missing or self.error_before or self.error_after
                    or self.added or self.removed or self.changed)


def diff_snapshots(before, after):
    """One BoardDiff per board key in either snapshot, sorted by key."""
    diffs = []
    for key in sorted(set(before["boards"]) | set(after["boards"])):
        b, a = before["boards"].get(key), after["boards"].get(key)
        d = BoardDiff(key=key, missing="before" if b is None else "after" if a is None else None,
                      error_before=b and b["error"], error_after=a and a["error"],
                      short_before=_short(b), short_after=_short(a))
        old, new = _locations(b), _locations(a)
        if old is not None:
            d.count_before, d.blank_before = len(old), sum(map(is_blank, old.values()))
        if new is not None:
            d.count_after, d.blank_after = len(new), sum(map(is_blank, new.values()))
        if old is not None and new is not None:
            d.added = sorted(new.keys() - old.keys())
            d.removed = sorted(old.keys() - new.keys())
            d.changed = [(i, old[i], new[i]) for i in sorted(old.keys() & new.keys())
                         if old[i] != new[i]]
        diffs.append(d)
    return diffs


def _side(count, blank):
    return f"{count} jobs, blank {blank}/{count}"


def _ids(ids, examples):
    shown = ", ".join(ids[:examples])
    more = len(ids) - examples
    return f"{shown}, ... {more} more" if more > 0 else shown


def _short_mark(d):
    """"  (incomplete after: read 20 of 39; before: unknown)", or "" when neither side
    came back incomplete. An unknown side is named only next to an incomplete one."""
    sides = (("before", d.short_before), ("after", d.short_after))
    marks = [f"incomplete {side}: {jobwatch.gap_text(s)}" for side, s in sides
             if isinstance(s, jobwatch.Shortfall)]
    if not marks:
        return ""
    marks += [f"{side}: unknown" for side, s in sides if s == UNKNOWN]
    return f"  ({'; '.join(marks)})"


def diff_lines(diffs, examples=5):
    """The diff report: one block per board, then a tally. `examples` caps the ids
    and location changes listed per board."""
    lines, unchanged, failed = [], 0, 0
    for d in diffs:
        head = len(lines)  # the board's first line, which carries its short mark
        if d.missing:
            present = "after" if d.missing == "before" else "before"
            count, blank = ((d.count_after, d.blank_after) if present == "after"
                            else (d.count_before, d.blank_before))
            error = d.error_after if present == "after" else d.error_before
            detail = f"fetch failed: {error}" if error else _side(count, blank)
            lines.append(f"{d.key}: only in {present} ({detail})")
        elif d.error_before or d.error_after:
            failed += 1
            parts = [f"fetch failed {side}: {err}" for side, err
                     in (("before", d.error_before), ("after", d.error_after)) if err]
            if not d.error_before:
                parts.append(f"(before: {_side(d.count_before, d.blank_before)})")
            elif not d.error_after:
                parts.append(f"(after: {_side(d.count_after, d.blank_after)})")
            lines.append(f"{d.key}: {' '.join(parts)}")
        elif d.unchanged:
            unchanged += 1
            lines.append(f"{d.key}: unchanged, {_side(d.count_after, d.blank_after)}")
        else:
            lines.append(f"{d.key}: {d.count_before} -> {d.count_after} jobs, "
                         f"blank {d.blank_before}/{d.count_before} -> "
                         f"{d.blank_after}/{d.count_after}")
            if d.added:
                lines.append(f"  + {len(d.added)} added: {_ids(d.added, examples)}")
            if d.removed:
                lines.append(f"  - {len(d.removed)} removed: {_ids(d.removed, examples)}")
            if d.changed:
                more = len(d.changed) - examples
                lines.append(f"  ~ {len(d.changed)} location(s) changed"
                             + (f", first {examples}:" if more > 0 else ":"))
                lines += [f"      {i}: {old!r} -> {new!r}" for i, old, new in d.changed[:examples]]
        lines[head] += _short_mark(d)
    changed = len(diffs) - unchanged - failed
    lines += ["", f"{len(diffs)} board(s): {unchanged} unchanged, {changed} changed, "
                  f"{failed} failed"]
    return lines


def _parse_args(argv):
    p = argparse.ArgumentParser(
        description="Snapshot per-job locations for selected boards, or diff two snapshots.")
    p.add_argument("--board", "-b", help="Only boards whose name or URL contains this (as jobwatch)")
    p.add_argument("--type", "-t", help="Only boards of this ATS type (as jobwatch)")
    p.add_argument("--out", "-o", help="Snapshot path (default: output/snapshot/snapshot-<time>.json)")
    p.add_argument("--diff", nargs=2, metavar=("BEFORE", "AFTER"), help="Compare two snapshots")
    p.add_argument("--examples", type=int, default=5,
                   help="Ids / location changes listed per board in a diff (default 5)")
    return p.parse_args(argv)


def main(argv=None, config_path=CONFIG_PATH):
    args = _parse_args(argv)

    if args.diff:
        before, after = (json.loads(Path(path).read_text()) for path in args.diff)
        for line in diff_lines(diff_snapshots(before, after), args.examples):
            print(line)
        return

    if not config_path.exists():
        sys.exit(f"No config found at {config_path}.")
    config = jobwatch.load_json(config_path, {})
    boards = jobwatch.select_boards(config.get("boards", []), board=args.board, kind=args.type)
    if not boards:
        sys.exit("No boards matched the filter.")
    fetch = jobwatch.make_fetcher(config)

    def progress(done, total, key, elapsed, jobs, error):
        status = f"{len(jobs)} jobs" if error is None else f"ERROR: {jobwatch._short_error(error)}"
        print(f"  [{done:2}/{total}] {key:32} {elapsed:5.1f}s  {status}", flush=True)

    stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    print(f"Snapshotting {len(boards)} board(s)...", flush=True)
    snap = take_snapshot(boards, fetch, workers=config["max_workers"], on_board=progress)
    snap = {"taken": stamp, "board": args.board, "type": args.type, **snap}

    if args.out:
        out = Path(args.out)
    else:
        OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        out = OUTPUT_DIR / f"snapshot-{stamp}.json"
    write_atomic(out, json.dumps(snap, indent=2, sort_keys=True) + "\n")
    failed = sum(1 for b in snap["boards"].values() if b["error"])
    short = sum(1 for b in snap["boards"].values() if b["short"])
    notes = []
    if failed:
        notes.append(f"{failed} board(s) failed to fetch")
    if short:
        notes.append(f"{short} board(s) came back incomplete")
    print(f"Saved to {out}" + (f"  ({', '.join(notes)})" if notes else ""))


if __name__ == "__main__":
    run_cli(main)
