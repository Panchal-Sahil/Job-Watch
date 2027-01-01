#!/usr/bin/env python3
"""snapshot.py — show what a code change does to live boards.

`--compare` fetches each board with a commit's code and with the checkout's own, one
right after the other, and prints the differences. The older way records every board's
per-job locations to a file, to diff two recordings made at different times. Read-only:
never writes seen.json, config.json or board_history.json.

    python3 snapshot.py --compare [COMMIT] --type oracle [--board NAME] [--examples N]
    python3 snapshot.py --type successfactors [--board NAME] [-o before.json]
    python3 snapshot.py --diff before.json after.json [--examples N]
"""

import argparse
import io
import json
import re
import subprocess
import sys
import tarfile
import tempfile
import threading
from collections import Counter, defaultdict
from concurrent.futures import Future
from contextlib import nullcontext
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from pathlib import Path

import jobwatch
from adapters.record import is_blank
from runtime import run_cli, write_atomic

CONFIG_PATH = jobwatch.CONFIG_PATH
OUTPUT_DIR = jobwatch.HERE / "output" / "snapshot"
WORKER = jobwatch.HERE / "fetch_worker.py"

# Each side's process has its own 8 Workday page threads per pod, so together they can
# have 16 requests open. Two boards at a time keep that under the ~19 concurrent
# requests a pod takes before it throttles (adapters/workday.py).
COMPARE_POD_LIMIT = 2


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


# -- --compare: the same boards, fetched with two versions of the code ----------------

@dataclass
class Fetched:
    """One board fetched with one version of the code. `incomplete` is the words for
    what it missed (jobwatch.gap_text), None when it was read in full."""
    jobs: list
    error: str = None
    incomplete: str = None


@dataclass
class _Round:
    """One fetch of a board with each version, `base` then `checkout`."""
    base: Fetched
    checkout: Fetched

    def __post_init__(self):
        self.failed = (bool(self.base.error), bool(self.checkout.error))
        self.found = _differences(self.base, self.checkout)


@dataclass
class Comparison:
    """A board's differences between two versions of the code: {(what, job id): (base's
    value, checkout's value)}. `what` is a job key, "only in base", "only in checkout",
    "error" or "incomplete"; the last two have no job id (None). `base` and `checkout`
    are the fetches they come from.

    `passing` counts the differences one round showed and its confirming round didn't,
    and `others` are the rounds that were no use for confirming. `unsteady` has the kinds
    of difference both rounds showed but never for the same job, {what: (jobs in one
    round, jobs in the other)}: code that drops other jobs on every fetch looks like that.
    `settled` is False when no second round could confirm the differences."""
    key: str
    base: Fetched
    checkout: Fetched
    differences: dict
    passing: int
    others: list
    unsteady: dict
    settled: bool

    @property
    def failed_with_both(self):
        return bool(self.base.error and self.checkout.error)


def _by_id(jobs):
    """{job id: job}. A repeated id gets a key per copy, so none hides another."""
    out, copies = {}, Counter()
    for job in sorted(jobs, key=lambda j: sorted(j.items())):
        copies[job["id"]] += 1
        n = copies[job["id"]]
        out[job["id"] if n == 1 else f"{job['id']} (copy {n})"] = job
    return out


def _error_text(error):
    """An error without the memory addresses requests puts in some, new on every fetch."""
    return error and re.sub(r"0x[0-9a-fA-F]+", "0x...", error)


def _differences(base, checkout):
    """Comparison.differences for one fetch of each. Jobs are only compared when both
    fetches worked."""
    found = {}
    if base.error or checkout.error:
        if _error_text(base.error) != _error_text(checkout.error):
            found["error", None] = (base.error, checkout.error)
        return found
    if base.incomplete != checkout.incomplete:
        found["incomplete", None] = (base.incomplete, checkout.incomplete)
    old, new = _by_id(base.jobs), _by_id(checkout.jobs)
    for i in old.keys() - new.keys():
        found["only in base", i] = (old[i], None)
    for i in new.keys() - old.keys():
        found["only in checkout", i] = (None, new[i])
    for i in old.keys() & new.keys():
        for name in old[i].keys() | new[i].keys():
            if old[i].get(name) != new[i].get(name):
                found[name, i] = (old[i].get(name), new[i].get(name))
    return found


def _compare_board(key, board, base, checkout):
    """Fetch a board with both versions, and again when they differ: live boards change
    between two fetches and fail now and then, so a difference counts only when a second
    round shows it too. Two rounds can confirm each other when the same sides failed in
    both; when a failure came or went, a third round decides. Rounds that failed with both
    confirm nothing about one that worked."""
    rounds = []
    unsteady, settled = {}, True
    while True:
        this = _Round(base(board), checkout(board))
        same_sides = [r for r in rounds if r.failed == this.failed]
        rounds.append(this)
        if not this.found and (len(rounds) == 1 or not any(this.failed)):
            used, confirmed = [this, *same_sides], {}
            break
        worked = next((r for r in rounds if not any(r.failed)), None)
        if same_sides and not (all(this.failed) and worked):
            used = [this, *same_sides]
            confirmed = {k: v for k, v in this.found.items() if k in same_sides[0].found}
            first, second = (Counter(what for what, _ in r.found) for r in (same_sides[0], this))
            unsteady = {what: (first[what], second[what]) for what in sorted(first & second)
                        if what not in {w for w, _ in confirmed}}
            break
        if len(rounds) == 3:
            # Nothing to confirm with. A round that worked with both says the most.
            this = worked or this
            used, confirmed, settled = [this], this.found, False
            break

    passing = {k for r in used for k in r.found} - confirmed.keys()
    others = [r for r in rounds if not any(r is u for u in used)]
    return Comparison(key, this.base, this.checkout, confirmed, len(passing), others,
                      unsteady, settled)


def compare_boards(boards, base, checkout, *, workers, pod_limit=COMPARE_POD_LIMIT,
                   on_board=None):
    """Fetch `boards` with two versions of the code and return a Comparison per board,
    sorted by key. `base` and `checkout` are callables, board -> Fetched. A board's
    fetches follow each other directly, in one of jobwatch.fetch_boards' threads.
    """
    boards = _unique(boards)
    key_of = {id(b): k for b, k in zip(boards, _board_keys(boards))}
    pods = defaultdict(lambda: threading.Semaphore(pod_limit))
    pod_slot = {id(b): pods[jobwatch._lane(b)] if b.get("type", "workday") == "workday"
                else nullcontext() for b in boards}
    out = []

    def fetch(board):
        with pod_slot[id(board)]:
            c = _compare_board(key_of[id(board)], board, base, checkout)
        out.append(c)
        return jobwatch.BoardResult(c.key, c.checkout.jobs, c.checkout.error)

    jobwatch.fetch_boards(boards, fetch, workers=workers, on_board=on_board)
    return sorted(out, key=lambda c: c.key)


def _notes(comparison, names):
    """What a board's other fetches showed, one line each."""
    notes = []
    if comparison.passing:
        notes.append(f"{comparison.passing} difference(s) in one fetch but not in another, "
                     "so not listed")
    for r in comparison.others:
        if not any(r.failed):
            notes.append(f"another fetch worked with both, with {len(r.found)} difference(s)")
        notes += [f"another fetch failed with {names[side]}: {jobwatch._short_error(got.error)}"
                  for side, got in (("base", r.base), ("checkout", r.checkout)) if got.error]
    return notes


def compare_lines(comparisons, base_name, examples=5):
    """The comparison report: one block per board, then a tally. `base_name` is what to
    call the base commit; `examples` caps the jobs listed per kind of difference."""
    names = {"base": base_name, "checkout": "checkout"}
    lines, same, failed = [], 0, 0
    for c in comparisons:
        groups = defaultdict(list)  # {what: [(job id, base's value, checkout's value)]}
        for (what, i), values in sorted(c.differences.items(),
                                        key=lambda d: (d[0][0], d[0][1] or "")):
            groups[what].append((i, *values))
        if "error" in groups:
            lines.append(f"{c.key}: DIFFERENT")
            lines += [f"  {name}: " + (f"fetch failed: {side.error}" if side.error
                                       else f"{len(side.jobs)} jobs")
                      for name, side in ((base_name, c.base), ("checkout", c.checkout))]
        elif c.failed_with_both:
            failed += 1
            lines.append(f"{c.key}: not compared, fetch failed with both: {c.checkout.error}")
        elif groups or c.unsteady:
            lines.append(f"{c.key}: DIFFERENT, {len(c.base.jobs)} -> "
                         f"{len(c.checkout.jobs)} jobs")
        else:
            same += 1
            lines.append(f"{c.key}: same, {len(c.checkout.jobs)} jobs")
        if c.base.incomplete and c.checkout.incomplete and "incomplete" not in groups:
            lines[-1] += f"  (incomplete with both: {c.checkout.incomplete})"
        if groups and not c.settled:
            lines.append("  ! seen in one fetch only: the others failed, so run it again")
        for what, (first, second) in c.unsteady.items():
            kind = (f"only in {names[what.removeprefix('only in ')]}"
                    if what.startswith("only in ") else f"{what} differs")
            lines.append(f"  ! {kind}: {first} job(s) in one fetch, {second} in another, "
                         "none of them the same")
        for what, rows in groups.items():
            if what == "error":
                continue
            if what == "incomplete":
                [(_, *sides)] = rows
                lines += [f"  {name}: " + (f"incomplete: {gap}" if gap else "read in full")
                          for name, gap in zip(names.values(), sides)]
            elif what.startswith("only in "):
                side = names[what.removeprefix("only in ")]
                lines.append(f"  {len(rows)} only in {side}: {_ids([r[0] for r in rows], examples)}")
            else:
                more = f", first {examples}" if len(rows) > examples else ""
                lines.append(f"  {what} differs in {len(rows)} job(s){more}:")
                lines += [f"      {i}: {old!r} -> {new!r}" for i, old, new in rows[:examples]]
        lines += [f"  note: {note}" for note in _notes(c, names)]
    lines += ["", f"{len(comparisons)} board(s): {same} same, "
                  f"{len(comparisons) - same - failed} different, {failed} failed with both"]
    return lines


class CodeProcess:
    """A process running the code in `folder` (fetch_worker.py). Call it with a board to
    get a Fetched, from any thread; a context manager, which ends the process."""

    def __init__(self, folder, config):
        self._lock = threading.Lock()
        self._waiting = {}  # request number: Future, None once the process has ended
        self._count = 0
        self._process = subprocess.Popen([sys.executable, str(WORKER), str(folder)], text=True,
                                         stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        try:
            self._send(config)
            started = self._process.stdout.readline()
        except BrokenPipeError:
            started = ""
        except BaseException:
            self._process.kill()
            raise
        if not started:
            self._process.wait()
            sys.exit(f"The code in {folder} didn't start: see the error above.")
        threading.Thread(target=self._read, daemon=True).start()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self._process.kill()
        self._process.wait()

    def _send(self, message):
        self._process.stdin.write(json.dumps(message) + "\n")
        self._process.stdin.flush()

    def _read(self):
        for line in self._process.stdout:
            reply = json.loads(line)
            with self._lock:
                future = self._waiting.pop(reply.pop("n"))
            future.set_result(Fetched(**reply))
        with self._lock:
            waiting, self._waiting = self._waiting, None
        for future in waiting.values():
            future.set_exception(RuntimeError("fetch_worker.py ended early"))

    def __call__(self, board):
        future = Future()
        with self._lock:
            if self._waiting is None:
                raise RuntimeError("fetch_worker.py ended early")
            self._count += 1
            self._waiting[self._count] = future
            self._send({"n": self._count, "board": board})
        return future.result()


def _git(*args):
    done = subprocess.run(["git", *args], cwd=jobwatch.HERE, capture_output=True)
    if done.returncode:
        sys.exit(f"git {args[0]} failed: {done.stderr.decode(errors='replace').strip()}")
    return done.stdout


def _compare(args, config, boards, progress):
    """The --compare command. The commit's code is unpacked to a temporary folder with
    `git archive`, which changes nothing in the repo, unlike a worktree."""
    sha = _git("rev-parse", "--verify", "--end-of-options",
               f"{args.compare}^{{commit}}").decode().strip()
    print(f"Comparing {len(boards)} board(s): {args.compare} ({sha[:7]}) -> this checkout...",
          flush=True)
    with tempfile.TemporaryDirectory(prefix="jobwatch-compare-") as folder:
        with tarfile.open(fileobj=io.BytesIO(_git("archive", "--format=tar", sha))) as tar:
            tar.extractall(folder, filter="data")
        with CodeProcess(folder, config) as base, CodeProcess(jobwatch.HERE, config) as checkout:
            found = compare_boards(boards, base, checkout, workers=config["max_workers"],
                                   pod_limit=min(COMPARE_POD_LIMIT, config["workday_pod_limit"]),
                                   on_board=progress)
    print()
    for line in compare_lines(found, args.compare, args.examples):
        print(line)


def _parse_args(argv):
    p = argparse.ArgumentParser(
        description="Compare live boards between two versions of the code, snapshot per-job "
                    "locations for selected boards, or diff two snapshots.")
    p.add_argument("--board", "-b", help="Only boards whose name or URL contains this (as jobwatch)")
    p.add_argument("--type", "-t", help="Only boards of this ATS type (as jobwatch)")
    p.add_argument("--out", "-o", help="Snapshot path (default: output/snapshot/snapshot-<time>.json)")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--compare", nargs="?", const="origin/main", metavar="COMMIT",
                      help="Fetch the boards now with COMMIT's code (default: origin/main, as last "
                           "fetched) and with this checkout's, and print the differences")
    mode.add_argument("--diff", nargs=2, metavar=("BEFORE", "AFTER"), help="Compare two snapshots")
    p.add_argument("--examples", type=int, default=5,
                   help="Ids / changes listed per board in a comparison or diff (default 5)")
    args = p.parse_args(argv)
    if args.compare and args.out:
        p.error("--out is for snapshots: --compare only prints")
    return args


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

    def progress(done, total, key, elapsed, jobs, error):
        status = f"{len(jobs)} jobs" if error is None else f"ERROR: {jobwatch._short_error(error)}"
        print(f"  [{done:2}/{total}] {key:32} {elapsed:5.1f}s  {status}", flush=True)

    if args.compare:
        _compare(args, config, _unique(boards), progress)
        return

    fetch = jobwatch.make_fetcher(config)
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
