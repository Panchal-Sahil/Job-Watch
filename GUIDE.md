# Job Watch — User Guide

This is the practical, start-here guide. If you've forgotten how any of this works,
read the section you need and run the commands as shown. Everything runs in a
terminal from the project folder:

```bash
cd /path/to/Job-Watch
```

---

## 1. What it does (the 30-second mental model)

You keep a list of company career pages in **`config.json`**. You run **`jobwatch.py`**.
It visits every board, keeps only the jobs that match your **filters** (early-career +
tech, in Canada, by default), and prints the ones it **hasn't shown you before**.

- It remembers what you've seen in **`seen.json`**, so the second run only shows *new*
  postings — not the same list again.
- **`probe.py`** is a helper: point it at any careers URL and it tells you what kind of
  system that company uses, and (optionally) adds it to your `config.json` for you.

No accounts, no database, nothing runs in the background. You run it when you want to check.

---

## 2. One-time setup

You need Python 3 and the `requests` library. You almost certainly already have both.
Check:

```bash
python3 --version          # any Python 3.x
python3 -c "import requests; print('requests ok')"
```

If `requests` is missing: `pip install --user requests`.

That's it. There's nothing to build or compile.

If you'll be changing code, also turn on the test hook (once per clone):

```bash
git config core.hooksPath .githooks
```

From then on every `git commit` runs the test suite first and is refused if a test fails.
It tests the files on disk, not just what you staged. To skip it for one commit (say, a
work-in-progress save), use `git commit --no-verify`.

---

## 3. Everyday use: check for new jobs

```bash
python3 jobwatch.py
```

What you'll see:

```
Fetching 696 boards (up to 32 at a time)...
  [  1/696] SOTI                             12 jobs
  [  2/696] Zebra Technologies               0 jobs
  ...
  [ 12/696] Some Company                     ERROR: HTTP 403

  1 newly failed:
    ! Some Company: HTTP 403
  30 still failing: 21 icims (since Dec 17), 9 phenom (since Dec 23)
  Failing 14+ days, check the URL: Old Company, Older Company
  4 newly incomplete:
    ~ Accenture: read 18,947 of about 39,393, stopped at the page limit
    ~ Acme: read 2,000 of an unknown total, stopped at the page limit
    ~ Globex: read 14 of an unknown total, stopped at page 2 of 3
    ~ Zed: all 21 received, 2 couldn't be read
  8 still incomplete

  3 new matching job(s):

  1. Software Developer Intern
      Shopify — Ottawa, ON  (Posted 2 days ago)
      https://shopify.wd3.myworkdayjobs.com/...

  No new matching jobs.        <- (if nothing new this run)
```

How to read it:
- The numbered lines are progress — how many jobs each board returned (before filtering).
- An `ERROR:` line means that one board failed (site down, blocked, changed). **One bad
  board never stops the run** — the others still work.
- The **summary** after the progress lines names only the failing and incomplete boards that
  are new, so one that has just broken stands out. A line with nothing to say is left out.
  - `newly failed` — it didn't fail the last time it was fetched. Its error is shortened.
  - `still failing` — it failed last time too, even with another error. These are counted
    per `type`, each with the date the earliest of them began failing.
  - `Failing 14+ days` — named once per outage, in the first run at least 14 days after the
    first failure. The careers page has probably moved: check its URL (`probe.py`, §4).
  - `newly incomplete` / `still incomplete` — the same for incomplete boards (next point).

  A successful fetch ends an outage, and a full read ends an incomplete streak: the next
  one counts as new. A failed fetch says nothing about completeness, so it leaves an
  incomplete streak as it was. The saved log in `output/jobwatch/` always lists every
  failed board with its full error, and every incomplete board.
- An **incomplete** board is missing some of its jobs, or some details of
  them. Its matches are still shown (and marked seen as usual), since a partial read beats
  nothing. It's either short (the site said it had more postings than jobwatch got), had
  rows that couldn't be read as postings, or had jobs whose location or date couldn't be
  read. Each line says which:
  - `read 20 of 39` — the site declared 39 postings and 20 came back.
  - `of about 39,393` — the total is an estimate, not an exact count: the site's own,
    or, for a Workday board past 2,000 postings, jobwatch's (see below).
  - `stopped at the page limit` — paging stopped at a fixed limit while more pages
    were left. jobwatch stops at one to guard against a site that never ends, and
    Workday serves at most 2,000 postings per search: jobwatch splits a bigger board
    into smaller searches, and one it can't split is read to 2,000. When even the
    estimate is too low to say how many were left, the total reads `an unknown total`.
  - `stopped at page 2 of 3` — a page came back with no new postings before the last
    page the site declared. `stopped at page 3 with more left` is the same for a site
    that only says whether more remain. The total is the site's job total, as in
    `read 14 of 45, stopped at page 2 of 3`, or `an unknown total` when it declares none.
  - `2 of them unreadable` — of the rows that did arrive, 2 couldn't be read as postings.
  - `all 21 received, 2 couldn't be read` — nothing was missed, but 2 of the rows
    couldn't be read, so those 2 jobs are lost.
  - `1 without a readable location or date` — in a Taleo Business Edition row. If the row
    had more or fewer cells than the site names columns (or the site named none), both
    are left out. If the location or date cell held text that may not be its value, such
    as a badge, or the date cell's text isn't a date in the site's format, just that one
    is. A job that ends up with both, from its own page, isn't counted. The job is kept,
    and shown as `[location unknown]` when the location is the part left out and it
    matches.

  Boards read in full print nothing extra, and so does a gap of 1–2 postings that's
  under 1% of the board: some sites declare a posting or two they never list, and a
  posting missed because the board changed mid-read shows up on the next run. A board
  that declares postings (or more pages) but returns none, or whose rows all came back
  unreadable, counts as failed, not incomplete.
- The block at the bottom is the payoff: **new jobs that matched your filters**, since the
  last time you ran it. They're numbered, so you can pick some for your inbox (below).

**Run it as often as you like.** Each run only surfaces what's new.

**Ctrl+C stops it immediately.** Results fetched so far are dropped, and `seen.json` and
`board_history.json` are left as they were, so your next run still shows everything the interrupted one would have.

### Sending picked jobs to an inbox folder (optional)

If you keep a folder of postings to work through, jobwatch can put the matches you pick
there, one Markdown file per job. Point the top-level `inbox_dir` in `config.json` at an
existing folder (a leading `~` stands for your home folder):

```json
"inbox_dir": "/path/to/inbox"
```

After the results, jobwatch asks:

```
  Add to inbox (e.g. 1 3 5-7, "all", Enter for none; p 1 3 to preview first): 1 3 5-7
  5 file(s) added to /path/to/inbox:
    + Shopify-SoftwareDeveloperIntern.md
    ...
```

- Type numbers, ranges or `all`, separated by spaces or commas. **Enter** adds nothing.
  A typo, a number that isn't on the list or a backwards range adds nothing, and the
  question is asked again.
- Each file starts with the job's title and `Company:`, `Location:`, `Posted:` and
  `URL:` lines. Below them goes the job description where jobwatch can fetch it. Where it
  can't, the file says `Description not fetched — paste it from the link above.`, and
  the list printed after the prompt marks that file `(description not fetched)`.
- Files are named `<Company>-<Role>.md`, with only letters and digits in each part. The
  role is the title without the words most matches share (intern, co-op, student, the
  season, the year, and small words like "and"), in capitals per word and cut to about
  24 characters: `Summer AI Data Scientist Intern` becomes `AIDataScientist`.
  If that name is taken, the posting's number is added when its id ends in one (four or
  more digits, `...Intern00417.md`), then a counter (`...Intern2.md`). A file already in the folder is never changed or overwritten.
- The list of files written also goes at the end of the saved log.
- The results, the log and `seen.json` are saved **before** the question, so Ctrl+C there
  loses only the inbox step. Every shown match is marked seen, picked or not.
- There's no question when nothing matched, on a `--raw` run, or when jobwatch isn't
  running in a terminal (redirected or scheduled), so an unattended run never waits for
  an answer. `--board` and `--type` runs ask as usual.
- A folder that doesn't exist is reported as an error and the step is skipped.
  jobwatch never creates it.

Without `inbox_dir`, none of this happens.

#### Reading descriptions before you pick

Put a `p` in front to preview matches instead of picking them: `p 1 3 5-7` or `p all`,
with the same rules for numbers and ranges. jobwatch fetches their descriptions, writes
them into one new Markdown file under `output/preview/`, prints its path, and asks again.
Preview as often as you like: nothing goes to the inbox until you answer without the `p`.

To have the file opened for you, set the optional top-level `preview_command` in
`config.json` to the program you read Markdown with, for example:

```json
"preview_command": "code"
```

- The command can carry arguments, with quotes around one that has spaces. The file's
  path is added at the end. It doesn't go through a shell, so `~`, `$HOME` and pipes
  aren't understood.
- jobwatch waits for the program to exit before it asks again. One that runs in the
  terminal (`less`) works; for one that keeps running until its window is closed, close
  the window to carry on. Until then, Ctrl+C goes to that program and doesn't
  end jobwatch.
- If the program can't be started or exits with an error, jobwatch says so and carries
  on. The path printed above it still works.
- A match whose description couldn't be fetched is in the file with its link and a note.
  Previewing or picking it again retries. A description that was fetched is reused for the
  rest of the run.
- Preview files aren't cleaned up. Delete `output/preview/` whenever you like.

### Checking only some boards

```bash
python3 jobwatch.py --board Akamai               # boards whose name or URL contains "Akamai"
python3 jobwatch.py --type oracle                # only boards of one type
python3 jobwatch.py --board Palo --type radancy  # both at once
python3 jobwatch.py --board Akamai --raw         # skip the filters, list every unseen job
```

`--board` matches case-insensitively, so `akamai` works too. `--raw` leaves `seen.json`
and `board_history.json` alone (see below).

### About `seen.json`
This file is jobwatch's memory of every job it has already shown you. You normally never
touch it. Two useful tricks:

- **"Show me everything again from scratch":** delete it — `rm seen.json`. The next run
  treats every current posting as new (expect a big list once).
- It's safe to delete anytime; it's just a cache and gets rebuilt.

> Note: a job is only marked "seen" if it actually **matched** your filters and was shown.
> So if you loosen your filters later, previously-hidden jobs can still show up.
> A `--raw` run marks nothing as seen — it's a read-only look, so your next normal run
> still shows the matches it listed.

### About `board_history.json`
This file is jobwatch's memory of which boards were failing or incomplete, and since when.
The summary uses it to tell a new problem from an old one. It's updated by every run except
a `--raw` one, which reads it but never changes it, and leaves the `Failing 14+ days` line
to your next normal run.

- A `--board` or `--type` run updates only the boards it fetched.
- A board is told apart by its name, type and URL together. Change one of them in
  `config.json` and it starts with no history. A board you remove is forgotten.
- It's safe to delete anytime: the next run reports every failing or incomplete board as
  new, and the 14 days start again.

---

## 4. Finding out what system a company uses: `probe.py`

When you find a company's careers page and want to add it, you first need to know what
kind of board it is. `probe.py` figures that out.

```bash
python3 probe.py https://www.somecompany.com/careers
```

It prints the detected system, how confident it is, and a ready-to-paste `config.json`
entry. Example:

```
  URL:      https://job-boards.greenhouse.io/anthropic  (HTTP 200, 69473 bytes)
  ATS:      greenhouse  [supported]   (confidence: high)
  Evidence: host matches greenhouse — confirmed via API (398 jobs)
  Slug:     anthropic

  config.json board entry:

    { "name": "Anthropic", "type": "greenhouse",
      "url": "https://job-boards.greenhouse.io/anthropic" }
```

Confidence levels:
- **high** — the URL is literally on a known job-board domain. Trust it.
- **medium** — the company's own site embeds a known board behind the scenes. Usually right.
- **low** — it *guessed* the company from the domain name. **Verify the listed jobs really
  are that company's** before trusting it.

Other things it might say:
- `[NOT SUPPORTED — no adapter]` — recognized the system (e.g. Brassring, Cornerstone) but
  jobwatch can't read it yet. See §8 to add support.
- `unknown` — couldn't identify it. Try pasting the *actual* job-listing URL (sometimes the
  jobs live in an embedded frame with its own URL).

### Adding it automatically with `--add`

```bash
python3 probe.py https://job-boards.greenhouse.io/anthropic --add
```

`--add` does a safety check first: it fetches the board **exactly the way jobwatch will**,
and only writes it into `config.json` if that fetch **succeeds**. A reachable board with
zero open jobs right now still gets added (with a note); a board that errors is refused.
A board that came back incomplete (see §3) is still added, and probe prints what it
missed, e.g. `The board came back incomplete: read 20 of 39. Adding it anyway.`
It also drops the new entry into the right place in the file (grouped with other boards of
the same type).

### Giving it the right company name

probe guesses a display name from the URL, which can come out ugly (`Jobs Ca`). Pin a
proper name three ways:

```bash
python3 probe.py https://careers.acme.com --name "Acme Corp"      # flag (single URL)
python3 probe.py "Acme Corp, https://careers.acme.com" --add      # inline, comma
python3 probe.py "Acme Corp	https://careers.acme.com" --add       # inline, TAB
```

(A *single* space between name and URL does **not** pin a name — that's so prose like
"apply at https://…" isn't misread.)

### Probing many at once

```bash
python3 probe.py URL1 URL2 URL3 --add          # several URLs in one go
python3 probe.py --file companies.md --add     # read URLs from a file
python3 probe.py --file - --add                # ...or from stdin (paste, then Ctrl-D)
```

`--file` is forgiving: it pulls every `http(s)` URL out of the file, so a **Markdown** list
(`- [Acme](https://...)`), a plain list, a table, or even prose all work. Headings (`#`)
and `<!-- comments -->` are ignored, and duplicate URLs are removed. Each line can also use
the `Name, url` / `Name<TAB>url` form to pin names. With several URLs it prints a summary at
the end and (`--add`) adds every one that verifies.

---

## 5. Adding a board by hand

You don't *need* probe — if you already know the type, just edit `config.json`. Boards live
in the `"boards"` array. Minimal entry:

```json
{ "name": "Shopify", "type": "workday",
  "url": "https://shopify.wd3.myworkdayjobs.com/en-CA/external" }
```

The supported `type` values are listed in **`README.md`**,
including `workday`, `greenhouse`, `lever`, `ashby`, `icims`, `oracle`, `taleo`, `jobvite`, etc.

Most boards need only `name`, `type`, `url`. A few need an override when the tool can't
figure something out from the URL alone — common ones:

| Field | When you need it |
|-------|------------------|
| `"site": "..."` | Workday board returns nothing — pin the site slug |
| `"host": "..."` | Oracle vanity domain — point at the real `*.oraclecloud.com` backend; Taleo careers page in front of the tenant — point at `<tenant>.taleo.net` |
| `"section": "..."` | Taleo tenant with several career sections — pick one (default: the tenant's own) |
| `"token"` / `"company"` / `"board"` | Greenhouse / Lever / Ashby behind a custom domain |
| `"query": ["intern", ...]` | Override the search keywords for one keyword-driven board |
| `"cid"` / `"ccId"` / `"lang"` | ADP board whose `url` is a company page that links to ADP. Copy the values from the ADP link's query string. ADP boards share one host, so give each one a `"name"` |
| `"domain": "company.com"` | Eightfold board where jobwatch can't read the API domain off the page |
| Filter params in the `url` | SuccessFactors and Avature apply the board URL's query string on the server. Set the company's Canada or student filters on its site, then paste that URL |
| `"resolve_multi_location": true` (top level of `config.json`) | Workday postings show "3 Locations" in place of real places. With this set, jobwatch opens each such job's page to read them, for titles that could pass your filters. It looks up blank Workday locations whether or not you set it |

When in doubt, let `probe.py --add` build the entry — it fills in the right overrides.

---

## 6. Tuning what counts as a "match" (filters)

All filtering lives under `"filters"` in `config.json`. Matching is **whole-word and
case-insensitive** — `intern` matches "Internship" but **not** "Internal". (A keyword
starting with `re:` is treated as a raw regex, for power-user cases.)

The knobs:

- **`title_groups`** — a list of keyword-lists. A job's title must match **at least one
  word in *every* group**. The default has two groups: group 1 = early-career words
  (intern, co-op, new grad, junior…), group 2 = tech words (software, security, data…).
  So a job must be *both* early-career *and* technical to show up.
  - A "Marketing Intern" matches group 1 but not group 2 → dropped.
  - A "Software Developer Co-op" matches both → kept.
- **`title_any`** — simpler alternative: keep if the title has *any* of these words.
  (Ignored if `title_groups` is set.)
- **`title_none`** — drop the job if its title has any of these (e.g. `senior`, `manager`,
  `lead`). A safety net against senior roles slipping through.
- **`location_any`** — keep only if the location mentions one of these (the default lists
  Canada and Canadian cities/provinces).
- **`location_none`**: drop foreign postings, meaning any job whose location has one of
  these (`united states`, `india`, …).
- **`location_rescue`**: keep a job that `location_none` would drop when its location
  matches one of these. You list the places to keep yourself. One posting can name
  several countries: "Remote (US | Canada)" matches `united states`, and drops unless
  `canada` is in `location_rescue`. Rescued jobs go on to the `location_any` check.
- **`re:` in location lists** — works in `location_any`, `location_none` and
  `location_rescue`. It's case-sensitive and sees the location exactly as the board
  wrote it, so it can catch "City ST" locations that have no comma:
  `"re:\\b(ON|BC|QC)\\s*$"` keeps "North York ON". (That is the JSON form, with each backslash doubled.)
  The example config's US-state pattern in `location_none` leaves out `CA`, because a
  board may write Canada as `CA`.
- **Jobs with no location** — some postings name no place anywhere in the board's data.
  If the location is blank (or only spaces), the location checks can't place the job, so
  they're skipped. The job is listed anyway, with `[location unknown]` where the location
  would be, and you decide whether it's relevant. The title checks still apply in full.
  Like any match, it's shown once and then remembered as seen.

### How to adjust it

- **Too few results?** Add more synonyms to a group, or remove a group entirely. Deleting
  group 2 from `title_groups` gives you *all* early-career roles, not just tech ones.
- **Too many / wrong results?** Add an extra group (every group is one more requirement),
  or add unwanted words to `title_none`.
- **Want to switch field** (say, from tech to finance)? Replace the words in group 2.
- **Turn off a check entirely?** Set its list to empty: `"location_any": []`.

### `query_terms` (top of the file)
Some big-company boards (Phenom, Eightfold, certain iCIMS) are too large to download whole,
so jobwatch *searches* them server-side using these keywords:

```json
"query_terms": ["intern", "co-op", "coop", "student", "graduate", "apprentice"]
```

This narrows those boards to early-career roles *before* your `filters` run. If you change
career focus, update this too (otherwise those boards only ever return interns/grads). A
single board can override it with its own `"query": [...]`.

### `request_delay_scale` (top of the file, optional)
Adapters that page through a board pause briefly between pages to stay polite. This one
number scales all of those pauses:

```json
"request_delay_scale": 0.2
```

`0.2` is the default (a fifth of the original pauses — measured as safe across every board
in this config). Set it to `1.0` to restore the original, more cautious timing, or `0` to
remove the pauses entirely. If a board ever starts failing with **HTTP 429** ("too many
requests"), raise this before changing any code.

---

## 7. Testing (does the code still work?)

There's an automated test suite covering the adapters and probe detection. It runs offline
(no network) in under a second:

```bash
python3 -m unittest discover -s tests
```

You want to see `OK` at the bottom. The same command runs automatically before each commit
once the hook is on (see §2), and on GitHub for every push and pull request
(`.github/workflows/tests.yml`), where a failing test fails the check.

Run a single test file while iterating:

```bash
python3 -m unittest tests.test_adapters        # adapter contract / regression tests
python3 -m unittest tests.test_detect          # probe detection tests
python3 -m unittest tests.test_detect -v       # verbose: list each test
```

The tests use Python's built-in `unittest` and fake the network (`tests/fakehttp.py`), so
they're deterministic — **keep it that way** (no `pip install pytest`); the whole project
is intentionally zero-extra-dependencies. `tests/test_standards.py` enforces this: it fails
if runtime code imports anything beyond the stdlib and `requests`, or if a test imports
anything beyond the stdlib. The rules a reviewer checks by hand are in `CODING_STANDARDS.md`.

### Testing a single board live

To try one ATS type (or one named board) against real data without running every board,
use jobwatch's own selection flags with `--raw`:

```bash
python3 jobwatch.py --type avature --raw                  # every avature board, unfiltered
python3 jobwatch.py --type avature --board Siemens --raw  # one board
python3 jobwatch.py --type avature --board Siemens        # one board, through your filters
```

`--raw` leaves `seen.json` alone, but it still hides jobs already in it. To see a board's
full list, move `seen.json` aside first and put it back after. Without `--raw` it's a
normal run: your filters and `query_terms` apply, and the matches get marked seen.

### Checking an adapter change didn't break other boards

`snapshot.py --compare` fetches the selected boards with the code of `origin/main` and with
your checkout's, uncommitted edits included, and prints the differences:

```bash
git fetch origin
python3 snapshot.py --compare --type successfactors          # same --type / --board as jobwatch
python3 snapshot.py --compare HEAD~1 --board Akamai          # against another commit
```

It compares all six fields of every job, fetch errors, and what an incomplete board missed.
Both sides use your `config.json`. Live boards change, so each board's two fetches follow
each other directly, and a board that differs is fetched again with both: a difference
seen for the same job both times is listed, and one that went away is only noted. A line
starting with `!` marks a difference to look into: the second fetch failed, or it showed the
same kind of difference for other jobs. The report lists the first 5 jobs per kind of difference
(`--examples N` for more). It changes no files: not `seen.json`, `config.json` or
`board_history.json`.

To compare two points in time instead, record snapshots and diff them. A snapshot
records, for every selected board, each job's id and location (plus the
board's fetch error, if it failed, and what it missed, if it came back incomplete).
Take one before your change and one after, then diff them:

```bash
python3 snapshot.py --type successfactors -o before.json   # same --type / --board as jobwatch
# ...edit the adapter...
python3 snapshot.py --type successfactors -o after.json
python3 snapshot.py --diff before.json after.json
```

The diff prints one block per board: job counts, ids only in one snapshot, ids whose
location changed (first 5; `--examples N` for more), and blank/total locations on each
side. A board that failed to fetch on one side shows its error, and its ids aren't
compared. A side that came back incomplete is marked on the board's line, e.g.
`(incomplete before: read 20 of 39)`, so ids missing from a partial read aren't mistaken
for removed jobs. Snapshots taken before this was recorded read as `unknown`. Both steps
are read-only: they never touch `seen.json` or `config.json`. Without `-o`, snapshots go
to `output/snapshot/`.

Two snapshots can differ even without a code change: boards add and drop postings, and
some return a different set from one fetch to the next. Take "after" soon after
"before", and take two "before" snapshots to see which boards are noisy.

---

## 8. Adding support for a brand-new system (writing code)

Each supported system is a small **adapter** in `adapters/<name>.py`. You only need this if
probe reports a system as `[NOT SUPPORTED — no adapter]` and you want it. The shape:

1. **Write `adapters/<name>.py`** with one function `fetch_<name>(board)` that fetches that
   system's jobs and returns a list of them. Build each job with `make_job` from
   `adapters/record.py`, which returns a dict with exactly these six keys:

   ```python
   { "id", "title", "location", "posted", "url", "company" }
   ```

   jobwatch checks this on every fetch: a job with a missing or extra key, a value that
   isn't a string, or a blank `id` fails that board, with an error naming the field.

   `id` is the dedup key, so it must be stable between runs. Give `make_job` a prefix
   (usually `"<type>:<company>"`) and the site's own id for the posting, or `None` if the
   posting has no id: `make_job` then makes one from the title and location. Pass the
   site's JSON through `drop_nulls` before reading it: it removes nulls, and list entries
   that are `""`, `[]` or `false`, so don't read a list by position. Then read fields
   with `x.get(key) or {}` rather than `x.get(key, {})`, because some sites send `""`,
   `[]` or `false` for an empty object. For HTML, make sure each pattern still matches an
   empty field and can't run on into the next posting. Join the parts of a location with
   `join_places`. Read the job list itself with `data["jobs"]`, so a response without one
   fails the board. When paging, count a page's rows before `drop_nulls`, and read the
   site's total with `declared_total` (`adapters/common.py`).
   Together these keep one odd posting from costing you the whole board.

   A paged adapter also reports how much of the board it read with `report_read`
   (`adapters/common.py`): distinct postings received, the site's latest total, rows it
   couldn't read, and whether a page limit stopped it (`distinct_postings` and
   `latest_total` there do the counting). That's what puts a board in the
   incomplete list instead of passing a partial read off as the whole board.

   `adapters/adp.py` is the example to copy. Shared helpers (`HTTP`, `HEADERS`,
   `BROWSER_UA`, `_slug_from_url`) live in `adapters/common.py`.

   If probe needs more than `name`, `type` and `url` to write a working config entry
   for this system — a pinned field like a real API host, or a better display name
   than the host gives — add an optional `probe_entry(url, page_html, slug, on_ats)`
   to the same file. It returns the fields to pin. The contract is in
   `adapters/__init__.py`, and `adapters/oracle.py` is a short example.

   To let the inbox step (§3) fill in job descriptions for this system, add an optional
   `describe(job, board)` that returns one job's description as plain text, or `""`.
   Without it, that system's inbox files say the description wasn't fetched. The
   contract is in `adapters/__init__.py` too. Two helpers in `adapters/common.py` do most
   of the work: if the system's job pages carry schema.org `JobPosting` data,
   `return job_page_description(job, board)` is the whole hook, as in
   `adapters/recruitee.py`; if its API sends the description as HTML, pass that through
   `html_to_text`, as `adapters/workday.py` does, or through `sections_text` when it comes
   in several parts, as in `adapters/workable.py`. Check the page's text first: some
   sites' `JobPosting` description is flattened or cut short, and their API is better.
   If the page marks the description some other way, parse `job_page_html(job, board)`
   yourself: `elements_html(page, match)` returns the inner HTML of the elements that
   mark it, as in `adapters/successfactors.py`, and `element_text(page, match)` the first
   one's text, as in `adapters/yello.py`; `adapters/dayforce.py` reads JSON the page embeds,
   and `adapters/zohorecruit.py` JSON embedded as a JS string (`js_unescape`).

2. **Register it in `adapters/__init__.py`**: add an import and a line in the `ADAPTERS`
   dict (`"<name>": fetch_<name>`). Both jobwatch and probe read this one registry.

3. **Teach probe to recognize it** in `probe/signatures.py`: add a row to `HOST_RULES`
   (if it has its own domain) and/or `HTML_SIGNATURES` (if it's embedded in company pages).
   For Greenhouse/Lever/Ashby-style boards that need an API double-check, add a confirmer
   in `probe/confirm.py`.

4. **List it in `README.md`**: add the system's name and `type` to the supported-platforms
   table.

5. **Supply a sample response** in `tests/faults.py`: add a `Sample` to `SAMPLES` with a
   board, one small valid response holding at least two postings, and where the postings
   are in it. The shared fault test removes each field and list entry in turn, then sends
   each as `""`, `[]` and `false`, and checks that the board's other postings survive. For
   a site that serves HTML or XML, it leaves each field empty instead.

6. **Run the tests** (`python3 -m unittest discover -s tests`). They check that every type
   probe can detect has a registered adapter, that the README table lists every registered
   type, and that a new adapter has a sample response, so they'll catch a half-finished
   addition.

---

## 9. Where everything lives

```
jobwatch.py         The main program — run this to check for jobs.
probe.py            Thin launcher for the probe tool (python3 probe.py ...).
snapshot.py         Compares live boards between two versions of the code; snapshots and their diff.
fetch_worker.py     Fetches boards with one version's code, for snapshot.py --compare.
inbox.py            Previews matches, and writes the ones you pick into your inbox folder (§3).
outages.py          Works out which failing or incomplete boards are new (§3).
runtime.py          Ctrl+C handling and safe file writes, shared by both.
config.json         YOUR data: the list of boards + your filters. Edit this.
seen.json           jobwatch's memory of jobs already shown (auto-managed, deletable).
board_history.json  Its memory of failing and incomplete boards (auto-managed, deletable).

adapters/           One file per supported system; each reads that system's jobs.
  common.py         Shared request headers / helpers.
  record.py         Builds each job; the rules for nulls, blanks and ids.
  workday.py, greenhouse.py, lever.py, ...

probe/              The probe tool, split into focused pieces:
  signatures.py     The detection rules (which URL/page = which system).
  confirm.py        Double-checks Greenhouse/Lever/Ashby via their public APIs.
  detect.py         The main detection logic.
  result.py         The structured result detection returns.
  config_io.py      Reads/writes config.json (the --add insertion).
  input_parse.py    Pulls names + URLs out of args and files.
  cli.py            Command-line handling.

tests/              Automated tests, offline (run with unittest).
.githooks/          The pre-commit hook that runs the tests (enable: see §2).
.github/workflows/  GitHub Actions: runs the tests on every push and pull request.
README.md           Front page: what it is, the supported `type` values, a quickstart.
CLAUDE.md           Notes for the AI assistant working on this repo.
GUIDE.md            This file.
```

---

## 10. Running it automatically (optional)

It's built to run by hand, but you can have cron run it on a schedule and log the output:

```cron
0 9,13,17 * * *  cd /path/to/Job-Watch && python3 jobwatch.py >> log.txt 2>&1
```

(Open your crontab with `crontab -e`.) That checks at 9am, 1pm, and 5pm daily and appends
results to `log.txt`. To get an actual notification (desktop/email/Discord), you'd hook into
the `new_jobs` list near the end of `main()` in `jobwatch.py`.

---

## 11. Troubleshooting

| Symptom | Likely cause / fix |
|---|---|
| `No config found...` | You're not in the project folder, or `config.json` is missing. `cd` into the folder. |
| A board shows `ERROR: HTTP 403` | That site is blocking automated requests, or changed its layout. The other boards are unaffected; you can leave it or remove the entry. |
| A board shows `0 jobs` every time | It may genuinely have nothing open, or its URL/overrides are off. Re-run `probe.py <url>` to re-check the entry. |
| Lots of irrelevant jobs | Tighten `filters` — add a group to `title_groups` or words to `title_none` (§6). |
| Nothing matches, ever | Filters too strict, or `query_terms` too narrow for the big boards. Loosen them (§6). |
| Same jobs show every run | `seen.json` may have been deleted or can't be written. Check the folder is writable. |
| A board that used to work now errors or returns `0 jobs` | Phenom, SuccessFactors, Eightfold, iCIMS careers-home, JazzHR, Jobvite, Avature, Yello and ZohoRecruit boards scrape HTML or search by keyword, so they can break when a company redesigns its careers site. Re-run `probe.py <url>`; if the page changed shape, the adapter needs a code fix. |
| probe says `unknown` | Try the real listings URL (sometimes inside an embedded frame), not the marketing page. |
| Want a clean slate | `rm seen.json` and run again — everything current is treated as new. |
