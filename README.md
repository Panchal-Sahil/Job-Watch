# Job Watch

Job aggregators rank by algorithm and lag hours behind the company's
own career page. jobwatch polls career boards, applies your filters, and
prints what's **new** since your last run. It tracks what you've seen,
so repeat runs show only fresh postings.

Terminal-only, no accounts, no database. Reads public career board APIs
for personal use.

Supports 28 ATS platforms. Other types plug in as small adapters.

| ATS | URL looks like | config `type` |
|-----|----------------|---------------|
| Workday | `company.wdN.myworkdayjobs.com/.../SITE` | `workday` |
| Greenhouse | `job-boards.greenhouse.io/<token>` | `greenhouse` |
| Lever | `jobs.lever.co/<company>` | `lever` |
| Ashby | `jobs.ashbyhq.com/<board>` | `ashby` |
| Phenom | `jobs.<company>.com/.../c/...` (page has `phApp`) | `phenom` |
| SuccessFactors | `careers.<company>.com/search/?...` | `successfactors` |
| Oracle HCM | `<host>.oraclecloud.com/hcmUI/.../sites/SITE/jobs` | `oracle` |
| Radancy/TalentBrew | `<host>/search-jobs?orgIds=...` | `radancy` |
| SmartRecruiters | `careers.smartrecruiters.com/<company>/` | `smartrecruiters` |
| BambooHR | `<sub>.bamboohr.com/careers` | `bamboohr` |
| Rippling | `ats.rippling.com/<slug>/jobs` | `rippling` |
| UKG/UltiPro | `recruiting.ultipro.ca/<TENANT>/JobBoard/<guid>/` | `ukg` |
| Dayforce | `jobs.dayforcehcm.com/<locale>/<namespace>/<board>` | `dayforce` |
| iCIMS | `<sub>.icims.com/jobs/search`, or a careers-home vanity domain | `icims` |
| Eightfold | `<host>/careers?...&pid=...&sort_by=...` (page has `pcsxConfig`) | `eightfold` |
| RippleMatch | `app.ripplematch.com/v2/public/company/<slug>` | `ripplematch` |
| JazzHR | `<tenant>.applytojob.com/apply` | `jazzhr` |
| Jobvite | `jobs.jobvite.com/<slug>` | `jobvite` |
| Avature | `<host>/en_US/careers/SearchJobs/?...` (page loads `avacdn.net`) | `avature` |
| Gem | `jobs.gem.com/<slug>` | `gem` |
| Workable | `apply.workable.com/<slug>` | `workable` |
| Yello | `<sub>.yello.co/job_boards/<board_id>` | `yello` |
| ZohoRecruit | `<org>.zohorecruit.com/jobs/<page>` | `zohorecruit` |
| ADP Workforce Now | `workforcenow.adp.com/mascsr/.../recruitment.html?cid=<uuid>&...` | `adp` |
| Oracle Taleo (Enterprise) | `<tenant>.taleo.net/careersection/<section>/jobsearch.ftl` | `taleo` |
| Oracle Taleo (Business Edition) | `<pod>.tbe.taleo.net/<pod>NN/ats/careers/v2/jobSearch?org=<ORG>&cws=<n>` | `taleo` |
| Teamtailor | `<company>.teamtailor.com/jobs`, or a careers domain loading `teamtailor-cdn.com` assets | `teamtailor` |
| Recruitee | `<company>.recruitee.com` | `recruitee` |
| Pinpoint | `<company>.pinpointhq.com`, or a careers domain Pinpoint serves (`www.lifeatvena.com`) | `pinpoint` |

- **Greenhouse/Lever/Ashby**: the slug comes from the last path segment. Override
  with `"token"`/`"company"`/`"board"`.
- **Phenom**: reads `phApp` config off the page, then queries the
  `/widgets` API with early-career keywords (intern/co-op/student/...). Override
  per board with `"query": ["intern", ...]`.
- **Eightfold**: reads the page's CSRF token and API domain, then pages
  `/api/pcsx/search`. Like Phenom, searches early-career keywords instead of
  pulling the whole company. Override per board with `"query"`. Pin the API
  domain with `"domain": "company.com"` if it can't be read from the page.

The keyword-driven adapters (Phenom, Eightfold, and iCIMS careers-home) share one
default keyword list: `"query_terms"` at the top level of `config.json`.
A board's own `"query"` takes precedence; leave it unset to use the default.
- **iCIMS**: two products behind one `type`. A `<sub>.icims.com` host is the
  classic HTML portal, fetched whole and filtered locally. A white-labeled vanity
  domain (`careers.amd.com`, `www.pepsicojobs.com`, …) runs the newer careers-home
  SPA; its `/api/jobs` endpoint takes keyword searches like Phenom/Eightfold.
- **SuccessFactors**: the board URL's filters apply server-side on both site
  generations, so put the company's Canada/student category or facet params in
  the URL. Newer Career Site Builder sites are fetched through their JSON jobs
  API, which gets the category, facet filters, keywords and location that the
  landing page derives from the URL (its `appParams`). Classic sites fall back to
  `tile-search-results` with the board URL's query string kept intact.
  On the newer Career Site Builder sites, if no standard location field is
  filled, locations come from the fields the page itself shows on result cards
  (e.g. a custom "Primary City" and "Country/Region").
  The JSON API sits behind replicas that order the same jobs differently, so the
  adapter re-pages (up to 4 passes) until it has every job the API's `totalJobs`
  declares. A board that can't fetch a page, or is still short after the last
  pass, shows as failed rather than passing with a partial list.
  Classic tile search breaks sort ties differently for each `startrow` window, so
  one offset pass repeats some jobs and skips others, and past its end it serves
  page 0 again instead of an empty page. The adapter pages each pass up to the
  total the search page declares (`jobRecordsFound` in the "More results" layout's
  config, else the "Results 1 – 25 of N" label), re-paging under up to 4
  sort orders until it has seen them all. A classic board whose search page
  declares no total while serving tiles, or that is still short after the last
  order, shows as failed.

- **Oracle HCM**: uses the Candidate Experience REST API (clean JSON).
  Vanity domains (e.g. `jobs.nokia.com`) proxy only the UI, not the API. For
  those, pass the real `*.oraclecloud.com` backend via `"host": "..."`.
- **Oracle Taleo (Enterprise)**: reads the career section's own job list
  (`jobsearch.ajax`), which needs no portal number and still answers when the
  section's search page redirects to a separate careers site. A company careers
  page in front of the tenant (e.g. `jobs.arup.com`) needs the tenant pinned as
  `"host": "<tenant>.taleo.net"`; probe does this. The career section comes from
  `"section"`, else the URL's `/careersection/<section>/`, else the tenant's own
  redirect to its default section. Each section picks its own columns, so
  location and posting date are found by their shape, not by position.
- **Oracle Taleo (Business Edition)**: the same `taleo` type, chosen when the URL
  is on `*.tbe.taleo.net`. The board URL itself must be the career website's,
  carrying the pod path (`/tre01/`), `org` and `cws`; any of its pages works
  (`jobSearch`, `searchResults`, the old `.jsp` pages). Jobs come from the search
  results HTML, paged through the `next` link each page names, in one session.
  The pod host serves many companies, so job ids include the `org`. Location and
  posting date are read from the columns the page's sort picker names, and dates
  by the format its date picker declares. A company page that only links to a
  Business Edition site is recognized but not supported: probe the
  `tbe.taleo.net` link instead.
- **Teamtailor**: reads the career site's public RSS feed (`<origin>/jobs.rss`,
  which the jobs page declares), so any page on the site works as the board URL.
  The whole board comes in one request. Location is each listed office's city and
  country (`München, Germany; London, United Kingdom`), else its own label.
- **Recruitee**: reads the tenant's public offers JSON (`<company>.recruitee.com/api/offers/`),
  so the whole board comes in one request. Location is each listed office's
  city, province/state and country (`Waterloo, Ontario, Canada; Markham, Ontario, Canada`).
  A company page that only links to its Recruitee site isn't detected: probe the
  `recruitee.com` link instead.
- **Pinpoint**: reads the site's public postings JSON (`<origin>/postings.json`),
  which a `pinpointhq.com` tenant and a careers domain Pinpoint serves both answer,
  so any page on the site works as the board URL and the whole board comes in one
  request. Location is the city and province, followed by the company's own label
  for the location when it names more (`Pune, Maharashtra (India - Resident - Pune)`);
  the label is often the only place the country appears. Pinpoint's JSON carries
  no posting date, so `posted` is blank. A company page that only links to its
  Pinpoint site isn't detected: probe the `pinpointhq.com` link instead.
- **Avature**: vanity portals (`jobs.siemens.com`, `emplois.bnc.ca`, `jobs.ea.com`)
  with no public JSON API. Jobs come from the listing HTML, paged by following
  the "Next" link. Put the company's early-career filter params **in the
  board URL**; they apply server-side. No keyword search fallback.
- **ADP Workforce Now**: every board shares one host and is keyed by the
  `cid` (plus `ccId`/`lang`) in the board URL's query string, so give each board
  a `"name"` — the host can't supply one. Fetches the whole board from the
  public staffing API. If the URL is a company page that links to ADP, pin
  `"cid"` (and optionally `"ccId"`, `"lang"`) as board fields; probe does this.
- **BambooHR**: fetches the whole board from the public `/careers/list` JSON.
  Remote postings have no office address. Their location comes from the region
  BambooHR lists for the role instead, with a `(Remote)` suffix
  (e.g. `Toronto, Ontario, Canada (Remote)`).
- **Yello**: search results carry no location, so it's read from each job's own
  page (`CAN-Waterloo`, or comma-joined offices), one request per job. Only jobs
  whose title could pass `filters` are looked up; the rest stay blank.

Phenom, SuccessFactors, Eightfold, the iCIMS careers-home SPA, JazzHR, Jobvite,
Avature, Yello, and ZohoRecruit scrape HTML or search by keyword. A site
redesign can break them, and some companies don't expose the standard endpoints.

## Setup

Requires Python 3 and `requests`.

```bash
cp config.example.json config.json
# edit config.json — add your boards and tune filters
python3 jobwatch.py                          # poll all boards
python3 jobwatch.py --board Akamai           # only boards matching "Akamai" (name or URL)
python3 jobwatch.py --type oracle            # only Oracle boards
python3 jobwatch.py --board Palo --type radancy  # combine both
python3 jobwatch.py --board Akamai --raw     # skip filtering, show every job (seen.json untouched)
```

To check an adapter change didn't move other boards, snapshot each board's per-job
locations before and after, then diff (read-only; `--type`/`--board` select as above):

```bash
python3 snapshot.py --type successfactors -o before.json   # ...change the adapter...
python3 snapshot.py --type successfactors -o after.json
python3 snapshot.py --diff before.json after.json         # per-board counts, ids, location changes
```

## Identifying a board's ATS (`probe.py`)

`probe.py` identifies which ATS a careers page runs on:

```bash
python3 probe.py https://www.somecompany.com/careers
python3 probe.py https://jobs.lever.co/acme --add        # append to config.json
python3 probe.py https://careers.acme.com --name "Acme"  # set the display name
python3 probe.py "Acme, https://careers.acme.com" --add  # ...or pin it inline
python3 probe.py URL1 URL2 URL3 --add                    # batch: many URLs at once
python3 probe.py --file urls.txt --add                   # batch from a file ('-' = stdin)
python3 probe.py --file companies.md --add               # ...including a Markdown file
```

Give a name inline as `Display Name, https://url`, or separate the two with a
**tab or 2+ spaces** (`Display Name<TAB>https://url`), so a pasted `Name<TAB>url`
list drops into a `--file`. One entry per line in a `--file`, or as a
quoted positional arg. Pinning a name prevents probe from guessing it from the
domain, which helps for boards whose host is an opaque tenant slug (`fil` →
"Fidelity Canada", `ejia` → "S&C Electric"). A single space between name and URL
does *not* pin (so prose like "apply at https://…" isn't misread); lines without a
name still work.

With several URLs, probe processes each and prints a summary; `--add` adds every
one that verifies. `--name` applies to a single URL only. `--file` pulls every
http(s) URL out of the file, so a **Markdown** list works as-is: `- [Name](url)`
links, bullets, tables, or prose. Probe skips Markdown headings (`#`),
`<!-- ... -->` comments, and duplicate URLs.

Probe tries three strategies, strongest first: the URL is an ATS domain; the
page **white-labels** a Greenhouse/Lever/Ashby backend (probe extracts the real
slug and confirms via the public API); or probe **guesses** the slug from the
domain (low confidence, so check that the listed jobs belong to the right
company). Probe also reports recognized-but-unsupported platforms (Brassring,
Cornerstone, etc.) or `unknown`, and prints a ready-to-paste `config.json` entry.

`--add` first **verifies the board works**: probe runs the same fetch jobwatch
would, and adds the board as long as that fetch **succeeds** (a reachable board
with zero current postings still goes in, with a note). Probe refuses a board
that errors, since it would fail on each run. Entries land in `config.json`
**in their ATS group** (one contiguous block per type, in canonical adapter
order), matching the file's style. Probe skips any type with no adapter.

## Adding a board

Open the company's careers page. If the URL looks like
`https://COMPANY.wdN.myworkdayjobs.com/.../SITE`, it's Workday. Add:

```json
{ "name": "Shopify", "type": "workday",
  "url": "https://shopify.wd3.myworkdayjobs.com/en-CA/external" }
```

The adapter derives the API endpoint from the URL. If a board returns nothing,
pass the site slug with `"site": "..."`.

When a Workday posting lists a placeholder like "3 Locations", or no location at
all (some tenants omit it from the list view), the adapter fetches that job's
detail page for the real locations. It does this only for titles that can pass
your filters. Blank locations are always looked up; the "N Locations" lookup
needs `"resolve_multi_location": true` at the top level of `config.json`.

Workday serves at most 2000 postings per query, and past that it repeats page 0.
When a board reports 2000, the adapter splits the query into slices on the board's
own non-location facets (job category, job type, ...), splitting again
until each slice is under 2000, and merges them by posting path. It never slices
on location facets, because HR mis-tags countries, or on multi-valued facets like
Skills, whose slices overlap and multiply the requests. A slice that no other
facet can narrow is read up to 2000, so Accenture (39k postings, most in one
Software Engineering slice) still comes back short. Boards under 2000 cost no extra requests.

## Filters

All matching is whole-word and case-insensitive (so `intern` matches "Internship"
but not "Internal"). A keyword starting with `re:` is a raw, case-sensitive
regex: `re:\bI{1,2}\b` in the level group counts a trailing entry-level roman
numeral ("Security Analyst **I**") as early-career, without matching mid/senior
"III" roles.

- `title_groups`: a list of keyword-lists. A title must match **at least one
  keyword in every group** (AND across groups, OR within a group). Use this to
  require two things at once, e.g. group 1 = early-career terms, group 2 = your
  tech domain. A "Client Advisor Intern" matches group 1 but not group 2, so it
  drops; a "Software Developer Co-op" matches both, so it stays.
- `title_any`: simpler alternative to `title_groups`. Keeps a job if the title
  contains at least one of these. Ignored when `title_groups` is set.
- `title_none`: drops a job if its title contains any of these (e.g. `senior`).
- `location_any`: keeps a job only if the location contains one of these.
- `location_none`: drops a job if its location contains any of these. Use this
  to filter out foreign postings.
- `location_rescue`: the exception to `location_none`. A location matching one
  of these survives even when `location_none` would drop it. Needed because one
  posting can name several countries: "Remote (US | Canada)" gets dropped by
  `location_none: "united states"` unless `canada` is in the rescue list.

`re:` works in all three location lists too. The pattern is case-sensitive and
runs against the location exactly as the board returned it (not lowercased), so
it can read a bare state or province code. Some Workday tenants write "City ST"
with no comma, which `, on` can't see; `re:\b(ON|BC|QC)\s*$` in `location_any`
catches "North York ON" without also matching "north york on" or "London". The
example config ships a Canadian-province pattern in `location_any` and
`location_rescue` and a US-state pattern in `location_none`. The state pattern
leaves out `CA`, which many boards use as Canada's country code.

### Tuning it
To **broaden** results, add words to a group (more synonyms = more matches).
To **narrow**, add a new group (every group is an extra requirement) or add
unwanted words to `title_none`. To go back to "all early-career roles," delete
the second (tech-domain) group from `title_groups`.

Leave a list empty (`[]`) to skip that check.

## Running it on a schedule (later)

Add a cron entry to run on a schedule:

```
0 9,13,17 * * *  cd /home/sp/Documents/Projects/Job-Watch && python3 jobwatch.py >> log.txt 2>&1
```

Hook into the `new_jobs` list at the end of `main()` for
desktop/email/Discord notifications.

## Adding other ATS platforms

Each ATS adapter reads a JSON API or scrapes HTML and returns a list of jobs.
Add `adapters/<name>.py` with a `fetch_<name>(board)` that returns the normalized
job dict (`id, title, location, posted, url, company`), then register it in the
`ADAPTERS` dict in `adapters/__init__.py`. If probe needs to pin extra config
fields for this type (or guess a better display name), define an optional
`probe_entry(url, page_html, slug, on_ats)` in the same module (contract in
`adapters/__init__.py`). Add detection rows in `probe/signatures.py`
(`HOST_RULES` / `HTML_SIGNATURES`), and optionally a confirmer in
`probe/confirm.py`. Run the tests — one checks every detectable type has an
adapter. Shared helpers (`HTTP`, `HEADERS`, `BROWSER_UA`, `TIMEOUT`,
`new_session`, `polite_sleep`, `_slug_from_url`, `name_from_slug`, `pin_slug`)
live in `adapters/common.py`.
