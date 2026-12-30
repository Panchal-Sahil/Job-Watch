"""ATS board adapters — one `fetch_<platform>(board)` per ATS type.

ADAPTERS is the registry: config.json's `type` selects the fetcher, and its
insertion order is the canonical group order probe --add writes config.json in.

A fetcher returns a list of jobs, each built with `make_job` from adapters/record.py.
The jobs' shape is enforced: the board fetch function runs that module's `check_job`
on every job, and one with a missing or extra key, a value that isn't a string or a
blank id fails the board with an error naming the field. So a lookup that fills in a
job afterwards must return a string too ("" when it finds nothing).

The record module also holds the rules for nulls, blanks and ids, so an adapter
doesn't write its own:

  - Pass a site's JSON through `drop_nulls` before reading it, including JSON
    embedded in a page (but not JSON that is sent back to the site). It also drops
    list entries that are "", [] or false, so a loop over a list of objects needs no
    guard. The list can be shorter than the site sent it: don't read it by position.
  - Then read a field with `x.get(key) or {}` (or `or []`, `or ""`), not
    `x.get(key, {})`. That default only covers a missing key, and some sites send
    "", [] or false for an object, list or text with nothing in it.
  - When parsing HTML, write each pattern so it still matches an empty field, and look
    for a posting's fields only inside that posting. Otherwise a posting with an empty
    field is dropped, or takes the next posting's value and hides it.
  - Read the job list itself with `data["jobs"]`: a response without one is a failure, not
    a board with no jobs. When paging, count a page's rows before `drop_nulls`, so empty
    ones don't make it look like the last page, and read the site's total with
    `common.declared_total`, which fails the board if it's missing and the page is full.
  - When paging, report how much of the board was read with `common.report_read` once
    the paging stops: distinct postings received (as the site identifies them, not by
    job id, and before the adapter filters any out), the latest total the site declared
    (or None), whether that total is an estimate, rows received but unreadable (they
    count as received too), jobs kept whose location or date the row didn't let it read, and no lookup filled (`unplaced`),
    and whether a fixed page limit stopped the read with pages left. A site with no total to
    compare against reports instead the page that came back with no new postings before the
    end it declared (a page count, or a flag that more remain). `common.distinct_postings`
    counts the postings and `common.latest_total` keeps the latest total (a page past the
    end can declare 0). Keep returning the jobs: a short board is reported, not failed. The
    board fetch function decides what is short, and fails a board that declares postings (or
    pages, or that more remain), or sends only unreadable rows, but returns none. Still
    raise for a page request that errors, a page that isn't a job listing, or a missing
    total the adapter needs. Calling an adapter directly, without the board fetch function,
    still works: the report then goes nowhere.
  - Join the parts of a location with `join_places`.
  - Give `make_job` the id prefix and the site's own id separately, and None for a
    posting that has no id. Set locations from the listing first; any lookup
    (`common.fill_blank_locations`, or `common.fill_blank_fields` when one request can
    fill more than the location) comes after the job is built.

Every adapter also supplies one small valid response in tests/faults.py, or one for
each product it reads (iCIMS, SuccessFactors and Taleo have two). The shared
fault test knocks its fields out one at a time, and for JSON also sends each field and
list entry as "", [] and false, and checks that the board's other postings survive. A
registered type without a sample fails the suite.

An adapter module may also define one optional probe hook, used when probe
builds a config entry for a board it detected:

    probe_entry(url, page_html, slug, on_ats) -> dict

`url` is the URL as given (before redirects), `page_html` its fetched HTML (may
be ""), `slug` the slug probe found (Greenhouse/Lever/Ashby only, else None),
and `on_ats` whether `url` is on the ATS's own host (a HOST_RULES match). Return
the fields this type needs pinned in the entry (e.g. {"host": ...}); a "name"
key is a display-name guess, used only when no API-provided name is known.
Without the hook the entry is just name (from the host), type and url.

An adapter module may also define one optional description hook, used by the inbox
step for the matches a user picks:

    describe(job, board) -> str

`job` is one of the adapter's own six-key jobs and `board` the config entry it came
from. Return the posting's description as plain text, or "" when there isn't one.
It is called one job at a time, for picked jobs only, so use the shared `HTTP`
session and `TIMEOUT`, and pass a site's JSON through `drop_nulls` as above. The
caller treats a raised exception like "": the job's file says the description wasn't
fetched. Without the hook every file the type produces says that. Two helpers in
common.py do the usual work: `job_page_description(job, board)` reads the description
from the job page's schema.org JobPosting data (via `page_description(url)`), and
`html_to_text(html)` turns a description an API sends as HTML into plain text
(`sections_text(sections)` does that for one sent in parts, each with an optional
heading). A type whose job pages mark the description some other way parses
`job_page_html(job, board)` itself: `elements_html(page, match)` gives the inner HTML of
the elements that mark it (`has_class` matches one class), as successfactors.py uses it,
`element_text(page, match)` the first one's text, as yello.py uses it,
`ld_description(page)` reads a JobPosting from a page in hand, and `js_unescape(s)`
decodes data a page hands its script as a JS string literal, as zohorecruit.py does.

`adapter_hook(type, name)` finds either hook: it looks in the module that defines
`ADAPTERS[type]`.
"""

import sys

from adapters.adp import fetch_adp
from adapters.ashby import fetch_ashby
from adapters.avature import fetch_avature
from adapters.bamboohr import fetch_bamboohr
from adapters.dayforce import fetch_dayforce
from adapters.eightfold import fetch_eightfold
from adapters.greenhouse import fetch_greenhouse
from adapters.icims import fetch_icims
from adapters.jazzhr import fetch_jazzhr
from adapters.jobvite import fetch_jobvite
from adapters.lever import fetch_lever
from adapters.oracle import fetch_oracle
from adapters.phenom import fetch_phenom
from adapters.pinpoint import fetch_pinpoint
from adapters.radancy import fetch_radancy
from adapters.recruitee import fetch_recruitee
from adapters.ripplematch import fetch_ripplematch
from adapters.rippling import fetch_rippling
from adapters.smartrecruiters import fetch_smartrecruiters
from adapters.successfactors import fetch_successfactors
from adapters.taleo import fetch_taleo
from adapters.teamtailor import fetch_teamtailor
from adapters.ukg import fetch_ukg
from adapters.workday import fetch_workday
from adapters.gem import fetch_gem
from adapters.workable import fetch_workable
from adapters.yello import fetch_yello
from adapters.zohorecruit import fetch_zohorecruit

ADAPTERS = {
    "workday": fetch_workday,
    "greenhouse": fetch_greenhouse,
    "lever": fetch_lever,
    "ashby": fetch_ashby,
    "phenom": fetch_phenom,
    "successfactors": fetch_successfactors,
    "oracle": fetch_oracle,
    "radancy": fetch_radancy,
    "smartrecruiters": fetch_smartrecruiters,
    "bamboohr": fetch_bamboohr,
    "rippling": fetch_rippling,
    "ripplematch": fetch_ripplematch,
    "ukg": fetch_ukg,
    "dayforce": fetch_dayforce,
    "icims": fetch_icims,
    "jazzhr": fetch_jazzhr,
    "jobvite": fetch_jobvite,
    "eightfold": fetch_eightfold,
    "avature": fetch_avature,
    "gem": fetch_gem,
    "workable": fetch_workable,
    "yello": fetch_yello,
    "zohorecruit": fetch_zohorecruit,
    "adp": fetch_adp,
    "taleo": fetch_taleo,
    "teamtailor": fetch_teamtailor,
    "recruitee": fetch_recruitee,
    "pinpoint": fetch_pinpoint,
}


def adapter_hook(kind, name):
    """The optional hook `name` (`probe_entry`, `describe`) from the module of
    ADAPTERS[kind], or None when the type or the hook doesn't exist."""
    module = sys.modules.get(getattr(ADAPTERS.get(kind), "__module__", None))
    return getattr(module, name, None)
