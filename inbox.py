"""The inbox step: write the matches a user picks into a folder, one Markdown file each,
after any previews of their descriptions.

send() writes the picks, and summary_lines() words its result. preview_numbers() tells a
preview request from a pick, preview() writes the one file it asks for, and open_file()
opens that. keep_descriptions() lets previews and the pick share fetched descriptions. jobwatch's main()
prompts and calls them; everything else (reading the answer, naming files, rendering
and writing them) happens here.
"""

import itertools
import os
import re
import shlex
import signal
import subprocess
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from adapters.record import is_blank
from runtime import write_atomic

NOT_FETCHED = "Description not fetched — paste it from the link above."
PREVIEW_NOT_FETCHED = "Description not fetched — read it at the link above."
ID_DIGITS = 4  # fewer trailing digits than this aren't a requisition number (UUID tails)
ROLE_LENGTH = 24  # the Role part is cut at the last whole word that fits
# Words nearly every match shares, so they don't tell one pick from another: the kind
# of term, the season, the year and small joining words. Dropped from the Role part.
_FILLER = re.compile(
    r"\b(?:internships?|interns?|co-?ops?|students?|stagiaires?|stages?|terms?"
    r"|summer|fall|autumn|winter|spring|[0-9]+\s*months?|months?|(?:19|20)[0-9]{2}"
    r"|and|of|the|in|for|to|at|en|et|de|des|du|la|le|les)\b", re.IGNORECASE)
FALLBACK = {"company": "Company", "role": "Job"}  # for a part with no letters or digits
_PICK = re.compile(r"([0-9]+)(?:-([0-9]+))?")  # ASCII digits only: int() takes others


class InvalidAnswer(ValueError):
    """The answer names no valid set of matches; nothing was written. Its message says
    which part is wrong."""


@dataclass(frozen=True)
class Written:
    path: Path
    described: bool  # False: the file says to paste the description from the link


def send(jobs, answer, folder, describe):
    """Write a file in `folder` for each job `answer` picks; return a Written for each.

    `jobs` are the shown matches, numbered from 1 in this order. `answer` is what the
    user typed: numbers and ranges separated by spaces or commas (`1 3 5-7`), or `all`;
    blank picks nothing. Raises InvalidAnswer, before writing anything, for any unknown
    token, out-of-range number or reversed range. `describe(job)` returns the job's
    description as text; "" or an exception means it wasn't fetched, and the file
    says to paste it from the link.
    """
    picked = [jobs[i] for i in _picks(answer, len(jobs))]
    written = []
    for job in picked:
        description = _description(job, describe)
        path = _free_path(Path(folder), job)
        write_atomic(path, _render(job, description))
        written.append(Written(path, bool(description)))
    return written


def preview_numbers(answer):
    """What follows the `p` in a preview request (`p 1 3 5-7`), "" for a bare `p`, or
    None when `answer` is a pick."""
    first, *rest = _tokens(answer) or [""]
    return " ".join(rest) if first.lower() == "p" else None


def preview(jobs, numbers, folder, describe):
    """Write the matches `numbers` names into one new file in `folder`, made if needed,
    and return its path.

    `jobs`, `numbers` and `describe` follow send's rules, including InvalidAnswer before
    writing anything, except that a blank `numbers` is invalid too.
    """
    picked = _picks(numbers, len(jobs))
    if not picked:
        raise InvalidAnswer("Type which matches to preview after the p, like p 1 3 5-7")
    text = "\n---\n\n".join(
        _render_preview(i + 1, jobs[i], _description(jobs[i], describe)) for i in picked)
    folder.mkdir(parents=True, exist_ok=True)
    stem = f"preview-{datetime.now():%Y-%m-%d_%H-%M-%S}"
    names = itertools.chain([stem], (f"{stem}-{n}" for n in itertools.count(2)))
    path = _first_free(folder, names)
    write_atomic(path, text)
    return path


def keep_descriptions(describe):
    """`describe`, asked once per job: a description it returned is kept and reused. A
    failed lookup ("" or an exception) isn't kept, so the next call tries again."""
    kept = {}

    def lookup(job):
        if job["id"] not in kept:
            description = describe(job)
            if is_blank(description):
                return ""
            kept[job["id"]] = description
        return kept[job["id"]]
    return lookup


def open_file(path, command):
    """Run `command`, split into arguments without a shell, with `path` as the last one,
    and wait for it to exit. Returns None, or why it failed. Until it exits, Ctrl+C is
    the program's alone: `less` uses it as a key."""
    if not isinstance(command, str):
        return "it isn't a string"
    # A handler that does nothing, not SIG_IGN: the program would inherit SIG_IGN.
    before = signal.signal(signal.SIGINT, lambda *_: None)
    try:
        args = shlex.split(command)
        if not args:
            return "it names no program"
        status = subprocess.run([*args, str(path)]).returncode
    except (OSError, ValueError) as e:  # ValueError: an unclosed quote
        return str(e)
    finally:
        signal.signal(signal.SIGINT, before)
    return f"it exited with status {status}" if status else None


def summary_lines(written, folder):
    """What send wrote, unindented, for stdout and the run log alike."""
    if not written:
        return ["Nothing added to the inbox."]
    return ([f"{len(written)} file(s) added to {folder}:"]
            + [f"  + {w.path.name}{'' if w.described else '  (description not fetched)'}"
               for w in written])


def _tokens(answer):
    return answer.replace(",", " ").split()


def _picks(answer, count):
    """The sorted 0-based indexes `answer` picks out of `count` matches."""
    picked = set()
    for token in _tokens(answer):
        if token.lower() == "all":
            picked.update(range(count))
            continue
        m = _PICK.fullmatch(token)
        if not m:
            raise InvalidAnswer(f"{token!r} isn't a number, a range like 5-7, or \"all\"")
        first, last = int(m[1]), int(m[2] or m[1])
        if first > last:
            raise InvalidAnswer(f"{token!r} runs backwards")
        if first < 1 or last > count:
            raise InvalidAnswer(f"{token!r} is outside 1-{count}")
        picked.update(range(first - 1, last))
    return sorted(picked)


def _description(job, describe):
    """The job's description as text, or "" when the lookup has none or fails: one job's
    failure costs only that job its description."""
    try:
        return (describe(job) or "").strip()
    except Exception:
        return ""


def _free_path(folder, job):
    """A path in `folder` nothing holds yet: the job's stem, then the stem plus its site
    id's trailing digits when there are at least ID_DIGITS of them (Workday's
    R-00417, not a UUID's last character), then the stem plus 2, 3, ... Appended
    bare, to keep one hyphen. Each file is written before the next is named, so a batch can't collide
    with itself either."""
    stem = _stem(job)
    digits = re.search(r"[0-9]*$", job["id"].rpartition(":")[2])[0]
    tries = itertools.chain([stem], [stem + digits] if len(digits) >= ID_DIGITS else [],
                            (f"{stem}{n}" for n in itertools.count(2)))
    return _first_free(folder, tries)


def _first_free(folder, names):
    # lexists: a dangling link is taken too, or os.replace would swap it out.
    return next(path for path in (folder / f"{name}.md" for name in names)
                if not os.path.lexists(path))


def _stem(job):
    """`<Company>-<Role>`: ASCII letters and digits only, so exactly one hyphen. The
    Role is the title without its _FILLER words (all of them, when that leaves
    nothing), in word-initial capitals (`AI` stays `AI`), cut to ROLE_LENGTH."""
    company = "".join(_words(job["company"])) or FALLBACK["company"]
    title = job["title"] or ""
    words = _words(_FILLER.sub(" ", title)) or _words(title)
    role = ""
    for word in (w[0].upper() + w[1:] for w in words):
        if len(role) + len(word) > ROLE_LENGTH:
            role = role or word[:ROLE_LENGTH]
            break
        role += word
    return f"{company}-{role or FALLBACK['role']}"


def _words(text):
    """The ASCII letter-and-digit runs in `text`, accents folded first (é -> e). Any
    other character, `·` or `株` alike, separates words."""
    folded = "".join(c for c in unicodedata.normalize("NFKD", text or "")
                     if not unicodedata.combining(c))
    return re.findall(r"[A-Za-z0-9]+", folded)


def _fields(job):
    where = "location unknown" if is_blank(job["location"]) else job["location"]
    return [f"Company: {job['company']}", f"Location: {where}",
            f"Posted: {job['posted']}", f"URL: {job['url']}"]


def _render(job, description):
    return "\n".join([job["title"], *_fields(job), "", description or NOT_FETCHED]) + "\n"


def _render_preview(number, job, description):
    return "\n".join([f"# {number}. {job['title']}", "", *(f"- {f}" for f in _fields(job)),
                      "", description or PREVIEW_NOT_FETCHED]) + "\n"
