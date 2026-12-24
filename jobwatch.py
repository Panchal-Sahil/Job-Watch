#!/usr/bin/env python3
"""jobwatch — poll company ATS boards and print new matching jobs."""

import argparse
import json
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import date, datetime
from itertools import zip_longest
from pathlib import Path
from urllib.parse import urlparse

import inbox
import outages
from adapters import common
from adapters import ADAPTERS, adapter_hook
from adapters import workday as workday_mod
from adapters.record import check_job, is_blank
from runtime import run_cli, write_atomic

INBOX_PROMPT = ('Add to inbox (e.g. 1 3 5-7, "all", Enter for none; '
                'p 1 3 to preview first):')

HERE = Path(__file__).resolve().parent
CONFIG_PATH = HERE / "config.json"
SEEN_PATH = HERE / "seen.json"
HISTORY_PATH = HERE / "board_history.json"  # failing and incomplete boards (outages.py)
OUTPUT_DIR = HERE / "output" / "jobwatch"
PREVIEW_DIR = HERE / "output" / "preview"


def _word_match(keyword, text):
    """Whole-word match allowing plural/-ship (intern -> interns/internship)."""
    pat = r"\b" + re.escape(keyword) + r"(s|ship|ships)?\b"
    return re.search(pat, text, re.IGNORECASE) is not None


def _location_match(keyword, text):
    # Boundary on alphanumeric ends only — ", pe" matched "Peoria", ", ab" matched "Abu Dhabi".
    pat = re.escape(keyword)
    if keyword[:1].isalnum():
        pat = r"\b" + pat
    if keyword[-1:].isalnum():
        pat = pat + r"\b"
    return re.search(pat, text, re.IGNORECASE) is not None


def _keyword_match(keyword, text, plain=_word_match):
    # re: prefix = raw case-sensitive regex against the text as given (so the
    # location keeps its case: "North York ON" vs "north york on"); otherwise
    # `plain` — whole-word for titles, _location_match for locations.
    if keyword.startswith("re:"):
        return re.search(keyword[3:], text) is not None
    return plain(keyword, text)


def _title_matches(title, filters):
    """Title half of matches(). Safe for adapters to skip location resolution
    when this returns False — matches() will reject regardless."""
    # title_groups: AND across groups, OR within each group.
    groups = filters.get("title_groups")
    if groups:
        for group in groups:
            if not any(_keyword_match(k, title) for k in group):
                return False
    else:
        title_any = filters.get("title_any", [])
        if title_any and not any(_keyword_match(k, title) for k in title_any):
            return False

    title_none = filters.get("title_none", [])
    if any(_keyword_match(k, title) for k in title_none):
        return False

    return True


def matches(job, filters):
    # Original case: plain keywords match case-insensitively, `re:` ones don't.
    loc = job["location"]

    if not _title_matches(job["title"], filters):
        return False

    # Nothing to place: the posting names no location anywhere. Show it rather
    # than drop it unseen; report_lines tags it "[location unknown]".
    if is_blank(loc):
        return True

    # location_none with location_rescue: drop foreign postings but rescue
    # ones also naming Canada ("Remote (United States | Canada)").
    loc_none = filters.get("location_none", [])
    if loc_none and any(_keyword_match(k, loc, _location_match) for k in loc_none):
        loc_rescue = filters.get("location_rescue", [])
        if not any(_keyword_match(c, loc, _location_match) for c in loc_rescue):
            return False

    loc_any = filters.get("location_any", [])
    if loc_any and not any(_keyword_match(k, loc, _location_match) for k in loc_any):
        return False

    return True


def load_json(path, default):
    if path.exists():
        text = path.read_text().strip()
        if not text:  # empty file from interrupted write
            return default
        return json.loads(text)
    return default


# A gap this small isn't short: some Oracle boards declare a posting or two they never
# list, and a posting missed through churn turns up on the next run. Both must hold.
IGNORED_GAP = 2          # postings, at most
IGNORED_GAP_SHARE = 0.01  # of the declared total, under


@dataclass(frozen=True)
class Shortfall:
    """What an adapter reported about how much of a board it read (see
    common.report_read for the fields)."""
    read: int
    total: int = None
    estimate: bool = False
    unreadable: int = 0
    limit: bool = False
    stopped_at: int = None
    pages: int = None
    unplaced: int = 0

    @property
    def short(self):
        """Fewer postings received than the site declared, beyond a tiny gap
        (IGNORED_GAP), a page limit that stopped the read with pages left, or pages
        that ran out before the end the site declared. Unreadable rows count as
        received: they're reported (see _shortfall), but never as a gap."""
        if self.limit or self.stopped_at is not None:
            return True
        gap = 0 if self.total is None else self.total - self.read
        return gap > 0 and not (gap <= IGNORED_GAP and gap < IGNORED_GAP_SHARE * self.total)


def _shortfall(reports):
    """The board's Shortfall from its adapter's reports, or None when it was read in
    full with every row readable and placed. A search run once per keyword reports each
    run: the board is incomplete when any run came up short against its own total or had
    unreadable or unplaced rows, and the numbers add up. Where pages ran out early, the
    first run that says so names the page."""
    if not any(r.short or r.unreadable or r.unplaced for r in reports):
        return None
    totals = [r.total for r in reports]
    early = _early_stop(reports)
    return Shortfall(read=sum(r.read for r in reports),
                     total=None if None in totals else sum(totals),
                     estimate=any(r.estimate for r in reports),
                     unreadable=sum(r.unreadable for r in reports),
                     limit=any(r.limit for r in reports),
                     stopped_at=early and early.stopped_at, pages=early and early.pages,
                     unplaced=sum(r.unplaced for r in reports))


def _early_stop(reports):
    """The first report whose pages ran out early, or None."""
    return next((r for r in reports if r.stopped_at is not None), None)


def _nothing_read(reports):
    """Why a board with no readable posting failed, or None when nothing arrived and
    the site declared nothing more to read: an empty board."""
    declared = sum(r.total or 0 for r in reports)
    if declared:
        return f"declares {declared:,} postings but returned none"
    early = _early_stop(reports)
    if early and early.pages:
        return f"declares {early.pages:,} pages but returned no postings"
    if early:
        return "says more postings remain but returned none"
    received = sum(r.read for r in reports)
    if received:
        return f"received {received:,} postings but could read none"
    return None


def gap_text(shortfall):
    """An incomplete board's gap in words: "read 18,947 of about 39,393", or "read 14 of
    an unknown total, stopped at page 2 of 3". A board that missed nothing but had
    unreadable or unplaced rows gets words that claim no gap: "all 21 received, 2
    couldn't be read"."""
    s = shortfall
    unplaced = (f", {s.unplaced:,} without a readable location or date"
                if s.unplaced else "")
    if (s.unreadable or s.unplaced) and not s.short and (s.total is None or s.read >= s.total):
        got = f"{s.read:,} received" if s.total is None else f"all {s.read:,} received"
        bad = f", {s.unreadable:,} couldn't be read" if s.unreadable else ""
        return got + bad + unplaced
    of = "an unknown total" if s.total is None else f"{'about ' if s.estimate else ''}{s.total:,}"
    text = f"read {s.read:,} of {of}"
    if s.unreadable:
        text += f", {s.unreadable:,} of them unreadable"
    if s.limit:
        text += ", stopped at the page limit"
    if s.stopped_at is not None:
        text += (f", stopped at page {s.stopped_at:,} of {s.pages:,}" if s.pages
                 else f", stopped at page {s.stopped_at:,} with more left")
    return text + unplaced


@dataclass
class BoardResult:
    """What one board's fetch came back with. `jobs` is empty when `error` is set;
    `shortfall` is set only when the board came back incomplete: short, or with rows
    it couldn't read or place."""
    name: str
    jobs: list
    error: str = None
    shortfall: Shortfall = None


def make_fetcher(config):
    """Build fetch_board(board) -> BoardResult from a loaded config.

    Also applies the config's process-wide adapter knobs (`request_delay_scale`,
    `workday_pod_limit`, both required). Call it once, before any fetch: Workday's
    per-pod semaphores capture POD_LIMIT the first time each pod is used.

    The returned fetch_board never raises, and fills config-level defaults into the
    board dict: `query` (from `query_terms`), `resolve_multi_location`, `title_ok`.
    It also hands each fetch its own `report_read` callable (common.report_read), so
    boards fetched at the same time can't report into each other. A board that came
    back short, or with rows it couldn't read or place, keeps its jobs and gets a
    `shortfall`; one that declares postings (or pages, or that more remain), or sends only rows it
    can't read, but returns none fails. So does one with a bad job record (check_job).
    """
    common.DELAY_SCALE = config["request_delay_scale"]
    workday_mod.POD_LIMIT = config["workday_pod_limit"]

    defaults = {}
    if config.get("query_terms"):
        defaults["query"] = config["query_terms"]
    if config.get("resolve_multi_location"):
        defaults["resolve_multi_location"] = True
    filters = config.get("filters", {})
    # Advisory hint: ignoring it is always correct — matches() still runs in
    # full, so this can only skip work, never surface a wrong job.
    defaults["title_ok"] = lambda t: _title_matches(t, filters)

    def fetch_board(board):
        name = board.get("name", board.get("url", "?"))
        kind = board.get("type", "workday")
        adapter = ADAPTERS.get(kind)
        if not adapter:
            return BoardResult(name, [], f"no adapter for type '{kind}'")
        # Made here, per fetch: in `defaults` it would be shared by concurrent boards.
        reports = []

        def collect(**fields):
            reports.append(Shortfall(**fields))

        try:
            jobs = adapter({**defaults, **board, "report_read": collect})
            # Readable postings, not len(jobs): an adapter may rightly filter them all out.
            if not sum(r.read - r.unreadable for r in reports):
                error = _nothing_read(reports)
                if error:
                    return BoardResult(name, [], error)
            for job in jobs:
                check_job(job)
            return BoardResult(name, jobs, shortfall=_shortfall(reports))
        except Exception as e:
            return BoardResult(name, [], str(e))

    return fetch_board


# Rough seconds per board by type, measured on a full run. Only the ordering matters.
_TYPE_WEIGHT = {"avature": 40, "yello": 35, "workday": 30, "radancy": 17, "oracle": 15,
                "successfactors": 15, "eightfold": 8, "smartrecruiters": 7, "icims": 5,
                "dayforce": 3, "phenom": 2}


def _lane(board):
    """Workday boards queue per pod (one rate limit each); everything else per type."""
    kind = board.get("type", "workday")
    if kind == "workday":
        return workday_mod._pod(urlparse(board.get("url", "")).netloc)
    return kind


def _schedule(boards):
    """Submission order: round-robin across lanes, heaviest lane first. Every pod and
    every slow type starts in the first round instead of waiting behind its config
    group, and no pod gets a run of workers stuck on its semaphore."""
    lanes = {}
    for b in boards:
        lanes.setdefault(_lane(b), []).append(b)
    order = sorted(lanes.values(), reverse=True,
                   key=lambda ls: sum(_TYPE_WEIGHT.get(b.get("type", "workday"), 1)
                                      for b in ls))
    return [b for rnd in zip_longest(*order) for b in rnd if b is not None]


def select_boards(boards, *, board=None, kind=None):
    """The --board / --type selection: `board` is a case-insensitive substring of the
    name or URL, `kind` an exact (case-insensitive) ATS type. None means no filter."""
    if board:
        needle = board.lower()
        boards = [b for b in boards if needle in b.get("name", "").lower()
                  or needle in b.get("url", "").lower()]
    if kind:
        boards = [b for b in boards if b.get("type", "").lower() == kind.lower()]
    return boards


def _short_error(error, width=140):
    # Head+tail: urllib3 puts host at front, cause at back.
    text = " ".join(str(error).split())
    if len(text) <= width:
        return text
    keep = (width - 3) // 2
    return f"{text[:keep]}...{text[-keep:]}"


def _parse_args():
    p = argparse.ArgumentParser(description="Poll ATS boards and print new matching jobs.")
    p.add_argument("--board", "-b", help="Only fetch boards whose name contains this string (case-insensitive)")
    p.add_argument("--type", "-t", help="Only fetch boards of this ATS type (e.g. greenhouse, workday)")
    p.add_argument("--raw", action="store_true", help="Skip filtering — show all unseen jobs, not just matches; doesn't update seen.json or board_history.json")
    return p.parse_args()


@dataclass
class RunResult:
    new_jobs: list   # unseen jobs to show, sorted by (company, title)
    failed: list     # [(board name, error)], sorted
    seen: set        # seen ids to persist after this run
    short: list = field(default_factory=list)  # [(board name, Shortfall)], sorted
    boards: dict = field(default_factory=dict)  # {shown job id: the board dict it came from}
    results: list = field(default_factory=list)  # fetch_boards' [(board, BoardResult)]


def fetch_boards(boards, fetch, *, workers, on_board=None):
    """The fetch step: fetch every board concurrently and return [(board, BoardResult)],
    in _schedule() order. `fetch` is make_fetcher's fetch_board.

    `on_board(done, total, name, elapsed, jobs, error)` is called per board as it
    completes, from the calling thread. It's for progress only.
    """
    def timed(board):
        start = time.monotonic()
        return fetch(board), time.monotonic() - start

    # Not `with`: its exit waits for every queued board, which would swallow a Ctrl+C.
    pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="jobwatch")
    try:
        pairs = [(b, pool.submit(timed, b)) for b in _schedule(boards)]
        for done, fut in enumerate(as_completed([f for _, f in pairs]), 1):
            result, elapsed = fut.result()
            if on_board:
                on_board(done, len(pairs), result.name, elapsed, result.jobs, result.error)
    except BaseException:
        pool.shutdown(wait=False, cancel_futures=True)
        raise
    pool.shutdown()
    return [(b, fut.result()[0]) for b, fut in pairs]


def choose_jobs(results, seen, filters, *, raw=False):
    """The choosing step: diff fetch_boards' results against `seen` and filter them.

    A job is new if its id is in neither `seen` nor earlier in this run. A normal
    run shows new jobs that pass `filters` and marks only those seen — so loosening
    a filter later still surfaces what it used to hide. `raw` shows every new job
    and marks nothing seen: it's a read-only look. `seen` itself is not mutated.
    `boards` maps each shown job's id to its board, so the job record keeps six keys.
    """
    seen_after, new_jobs, failed, short = set(seen), [], [], []
    shown = {}  # job id: board
    for board, result in results:
        if result.error:
            failed.append((result.name, result.error))
            continue
        if result.shortfall:
            short.append((result.name, result.shortfall))
        for job in result.jobs:
            if job["id"] in seen or job["id"] in shown:
                continue
            if raw or matches(job, filters):
                shown[job["id"]] = board
                new_jobs.append(job)
                if not raw:
                    seen_after.add(job["id"])

    new_jobs.sort(key=lambda j: (j["company"], j["title"]))
    return RunResult(new_jobs=new_jobs, failed=sorted(failed), seen=seen_after,
                     short=sorted(short, key=lambda s: s[0]), boards=shown,
                     results=results)


def run(boards, fetch, seen, filters, *, workers, raw=False, on_board=None):
    """One whole run: fetch_boards, then choose_jobs."""
    results = fetch_boards(boards, fetch, workers=workers, on_board=on_board)
    return choose_jobs(results, seen, filters, raw=raw)


def report_lines(result):
    """The new-jobs block, unindented. Shared by stdout and the saved log."""
    if not result.new_jobs:
        return ["No new matching jobs."]
    lines = [f"{len(result.new_jobs)} new matching job(s):", ""]
    width = len(str(len(result.new_jobs)))
    # Numbered from 1, so the inbox prompt can name matches by number.
    for number, job in enumerate(result.new_jobs, 1):
        where = "[location unknown]" if is_blank(job["location"]) else job["location"]
        lines += [f"{number:>{width}}. {job['title']}",
                  f"    {job['company']} — {where}  ({job['posted']})",
                  f"    {job['url']}",
                  ""]
    return lines


def short_lines(result):
    """The saved log's incomplete-board block, naming every one; [] when every board was
    read in full."""
    if not result.short:
        return []
    return ([f"{len(result.short)} board(s) came back incomplete:"]
            + [f"  ~ {name}: {gap_text(gap)}" for name, gap in result.short])


def _day(day, today):
    """A date as "Dec 5", with the year when it isn't this year's."""
    return f"{day:%b} {day.day}" + (f", {day.year}" if day.year != today.year else "")


def outage_lines(changes, today):
    """stdout's summary of the failing and incomplete boards, unindented: what's new in
    detail, repeats as counts. [] when there are none. The saved log names them all."""
    lines = []
    if changes.newly_failed:
        lines.append(f"{len(changes.newly_failed)} newly failed:")
        lines += [f"  ! {name}: {_short_error(error)}" for name, error in changes.newly_failed]
    if changes.still_failing:
        kinds = ", ".join(f"{count} {kind} (since {_day(since, today)})"
                          for kind, count, since in changes.still_failing)
        lines.append(f"{sum(count for _, count, _ in changes.still_failing)} still failing: {kinds}")
    if changes.long_failing:
        lines.append(f"Failing {outages.LONG_DAYS}+ days, check the URL: "
                     f"{', '.join(changes.long_failing)}")
    if changes.newly_short:
        lines.append(f"{len(changes.newly_short)} newly incomplete:")
        lines += [f"  ~ {name}: {gap_text(gap)}" for name, gap in changes.newly_short]
    if changes.still_short:
        lines.append(f"{changes.still_short} still incomplete")
    return lines


def describe_job(job, board):
    """The job's description from its adapter's optional `describe` hook, or "" for a
    type without one. It may raise: the inbox step treats that as "not fetched"."""
    hook = adapter_hook(board.get("type", "workday"), "describe")
    return hook(job, board) if hook else ""


def _preview(jobs, numbers, describe, command):
    """Write one preview file and open it with `command`, the `preview_command` setting.
    Its path is always printed: with no command, or one that fails, that's the way in."""
    path = inbox.preview(jobs, numbers, PREVIEW_DIR, describe)
    print(f"  Preview: {path}", flush=True)
    if command:
        error = inbox.open_file(path, command)
        if error:
            print(f"  ! preview_command failed: {error}. Open the file above yourself.")


def _inbox_step(folder, result, log_path, preview_command):
    """Ask which shown matches go to `folder`, previewing any asked for first, write
    them, and report what was written on stdout and at the end of the run log. A missing
    folder is an error, and is never created."""
    if not folder.is_dir():
        lines = [f"! Inbox folder not found: {folder} (the inbox step is skipped)"]
        print(f"\n  {lines[0]}", file=sys.stderr)
    else:
        describe = inbox.keep_descriptions(
            lambda job: describe_job(job, result.boards[job["id"]]))
        print()
        while True:
            try:
                answer = input(f"  {INBOX_PROMPT} ")
            except EOFError:  # Ctrl+D: the same as Enter
                answer = ""
            numbers = inbox.preview_numbers(answer)
            try:
                if numbers is None:
                    written = inbox.send(result.new_jobs, answer, folder, describe)
                    break
                _preview(result.new_jobs, numbers, describe, preview_command)
            except inbox.InvalidAnswer as e:
                did = "added" if numbers is None else "previewed"
                print(f"  {e}. Nothing was {did}; try again.")
        lines = inbox.summary_lines(written, folder)
        for line in lines:
            print(f"  {line}")
    with log_path.open("a", encoding="utf-8") as log:  # it already ends in a blank line
        log.write("\n".join(lines) + "\n")


def main():
    if not CONFIG_PATH.exists():
        sys.exit(
            f"No config found. Copy config.example.json to {CONFIG_PATH.name} and add your boards."
        )

    args = _parse_args()
    config = load_json(CONFIG_PATH, {})
    all_boards = config.get("boards", [])
    workers = config["max_workers"]
    fetch = make_fetcher(config)
    seen = set(load_json(SEEN_PATH, []))
    history = load_json(HISTORY_PATH, {})

    boards = select_boards(all_boards, board=args.board, kind=args.type)
    if not boards:
        sys.exit("No boards matched the filter.")

    def progress(done, total, name, elapsed, jobs, error):
        status = f"{len(jobs)} jobs" if error is None else f"ERROR: {_short_error(error)}"
        print(f"  [{done:2}/{total}] {name:32} {elapsed:5.1f}s  {status}", flush=True)

    total = len(boards)
    print(f"Fetching {total} board(s) (up to {workers} at a time)...", flush=True)
    result = run(boards, fetch, seen, config.get("filters", {}),
                 workers=workers, raw=args.raw, on_board=progress)

    today = date.today()
    changes, history = outages.compare(result.results, history, all_boards, today, raw=args.raw)
    summary = outage_lines(changes, today)
    if summary:
        print()
        for line in summary:
            print(f"  {line}")

    body = report_lines(result)
    print()
    for line in body:
        print(f"  {line}" if line else "")

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    out_path = OUTPUT_DIR / f"jobwatch-{stamp}.out"

    flag_parts = []
    if args.board:
        flag_parts.append(f"--board {args.board}")
    if args.type:
        flag_parts.append(f"--type {args.type}")
    if args.raw:
        flag_parts.append("--raw")
    lines = [f"Run: {stamp}  |  Boards: {total}  |  Flags: {', '.join(flag_parts) or 'none'}"]
    if result.failed:
        lines.append(f"\n{len(result.failed)} board(s) failed:")
        lines += [f"  ! {name}: {error}" for name, error in result.failed]
    short = short_lines(result)
    if short:
        lines += [""] + short
    lines += [""] + body

    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"  Saved to {out_path.relative_to(HERE)}")

    write_atomic(SEEN_PATH, json.dumps(sorted(result.seen), indent=0))
    if not args.raw:
        write_atomic(HISTORY_PATH, json.dumps(history, indent=1, sort_keys=True))

    # Last, after the log and the state files: a Ctrl+C at the prompt loses only this step.
    inbox_dir = config.get("inbox_dir")
    if inbox_dir and not args.raw and result.new_jobs and sys.stdin.isatty():
        _inbox_step(Path(inbox_dir).expanduser(), result, out_path,
                    config.get("preview_command"))


if __name__ == "__main__":
    run_cli(main)
