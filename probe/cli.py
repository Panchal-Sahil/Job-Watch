"""Command-line entry point for probe."""

import argparse
import sys
from datetime import datetime
from pathlib import Path

from adapters import ADAPTERS
from jobwatch import gap_text
from probe.config_io import CONFIG_PATH, _append_to_config, _format_entry, _verify
from probe.detect import probe
from probe.input_parse import _collect_entries

OUTPUT_DIR = Path(__file__).resolve().parent.parent / "output" / "probe"


def _handle_one(url, name, do_add):
    """Probe one URL, print its report, optionally add it."""
    res = probe(url)
    if name and res.config:
        res.config["name"] = name
        res.name = name

    print(f"\n  URL:      {url}  {res.note}")
    if not res.type:
        if res.other:
            print(f"  ATS:      {res.other}  [NOT SUPPORTED — no adapter]")
            print(f"  Evidence: {res.evidence}")
            return f"{res.other} (no adapter)"
        print("  ATS:      unknown — no known ATS signature found.")
        print("  Try the actual job-board/iframe URL, or it may be a bespoke/JS-injected site.")
        return "unknown"

    supported = res.type in ADAPTERS
    tag = "supported" if supported else "NO ADAPTER"
    print(f"  ATS:      {res.type}  [{tag}]   (confidence: {res.confidence})")
    print(f"  Evidence: {res.evidence}")
    if res.slug:
        print(f"  Slug:     {res.slug}")
    print("\n  config.json board entry:\n")
    print(_format_entry(res.config))

    if not do_add:
        print("\n  (re-run with --add to append it to config.json — it's added"
              " only if the board actually fetches jobs)")
        return f"{res.type} (not added)"

    if not supported:
        print(f"\n  Not added: '{res.type}' has no adapter yet.")
        return f"{res.type} (no adapter, skipped)"

    # 0 jobs is valid (nothing open right now), and so is an incomplete board; only
    # errors block the add.
    print("\n  Verifying (fetching the board the same way jobwatch will)...")
    result = _verify(res.config)
    if result.error:
        print(f"  Not added: board returned an error — {result.error}.")
        return f"{res.type} (NOT added: error — {result.error})"

    n = len(result.jobs)
    if n == 0:
        note = "fetched 0 jobs — board is reachable but has no postings right now"
    else:
        note = f"fetched {n} job{'s' if n != 1 else ''}"
    # An incomplete board is still worth adding: a partial read beats none.
    if result.shortfall:
        gap = gap_text(result.shortfall)
        print(f"  ! The board came back incomplete: {gap}. Adding it anyway.")
        note += f", came back incomplete: {gap}"
    group, count = _append_to_config(res.config)
    print(f"  ✓ Added to {CONFIG_PATH.name} in the '{group}' group "
          f"({count} of this type) — {note}")
    return f"{res.type} ✓ added — {note}"


def main():
    ap = argparse.ArgumentParser(description="Detect which ATS one or more careers URLs run on.")
    ap.add_argument("urls", nargs="*",
                    help="Careers URLs, or 'Name, url' / 'Name<TAB>url' to pin the name")
    ap.add_argument("--file", help="Read URLs (or 'Name, url' lines) from a file ('-' for stdin)")
    ap.add_argument("--name", help="Display name (only applied when given a single URL)")
    ap.add_argument("--add", action="store_true",
                    help="Add to config.json — only boards that fetch without error")
    args = ap.parse_args()

    entries = _collect_entries(args)
    if not entries:
        ap.error("give at least one URL (positional or 'Name, url') or --file")
    if args.name and len(entries) > 1:
        ap.error("--name only works with a single URL")

    summary = []
    for name, url in entries:
        try:
            status = _handle_one(url, name or args.name, args.add)
        except Exception as e:
            print(f"\n  URL:      {url}\n  ERROR: {e}")
            status = f"ERROR: {e}"
        summary.append((name or args.name, url, status))

    if len(entries) > 1:
        print("\n" + "=" * 70 + "\n  Summary:\n")
        for sname, url, status in summary:
            if sname:
                print(f"  {sname:20}  {status:42}  {url}")
            else:
                print(f"  {status:42}  {url}")
    print()

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    out_path = OUTPUT_DIR / f"probe-{stamp}.out"

    lines = []
    flag_parts = []
    if args.file:
        flag_parts.append(f"--file {args.file}")
    if args.name:
        flag_parts.append(f"--name {args.name}")
    if args.add:
        flag_parts.append("--add")
    lines.append(f"Run: {stamp}  |  URLs: {len(entries)}  |  Flags: {', '.join(flag_parts) or 'none'}")
    lines.append("")

    for sname, url, status in summary:
        if sname:
            lines.append(f"{sname}  |  {url}  |  {status}")
        else:
            lines.append(f"{url}  |  {status}")

    out_path.write_text("\n".join(lines) + "\n")
    print(f"  Saved to {out_path.relative_to(OUTPUT_DIR.parent.parent)}")
