"""Oracle Taleo ATS adapter. Enterprise career sections (<tenant>.taleo.net/careersection)
and Business Edition career websites (<pod>.tbe.taleo.net/<pod>NN/ats/careers).

Enterprise: reads the career section's own job list (jobsearch.ajax), which needs
no portal number and still answers when the section's search page redirects to a
separate careers site. A company
careers page in front of the tenant (e.g. jobs.arup.com) needs the tenant pinned as
`"host": "<tenant>.taleo.net"`; probe does this. The section comes from
`"section"`, else the URL's /careersection/<section>/, else the tenant's redirect
to its default section. Each section picks its own columns, so a job's location
and posting date are found by their shape, not by position. A job is found by the
run of id fields it opens with, which a posting with no id leaves empty.

Business Edition: the same `taleo` type, chosen when the URL is on
*.tbe.taleo.net. The board URL must be the career website's, carrying the pod path
(/tre01/), `org` and `cws`; any of its pages works (jobSearch, searchResults, the
old .jsp pages). Jobs come from the search results HTML in one session, paged
through the next-page link each page names. A site can leave the job total off its
results page (CATSA); paging then ends at the page that names no next one. The pod
host serves many companies, so job ids include the `org`. Location and posting
date come from the columns the page's sort picker names, and dates are parsed in the
format its date picker declares. A row can leave out either, or both (CATSA's sort
picker names the title alone): a job still without one, whose title could pass the
filters, gets it from its own page's JobPosting data, where the tenant's job pages have
it. A company page that only links to a Business Edition site is recognized but not
supported: probe the tbe.taleo.net link instead.

Both report the read (common.report_read): a board that ends with fewer jobs than
the site declares keeps them and reports the gap. Enterprise compares against the
latest total from a page with jobs, since one past the end can declare 0; a job is
only found by its id run, so it has no unreadable rows to report. Business Edition
reads each row from its job link up to the next one, and counts a job link its row
pattern can't read as unreadable, without touching the rows around it. A row whose
cells don't match the columns keeps its job, without location and date; a location or
date cell with text in a <div> inside it, or split in parts by one, leaves just that one
out. Either row is reported as unplaced, unless its job's page completes both values.
Text in inline markup (a <span> badge) stays in its title's or cell's value, a space
apart, and isn't reported, except in a date cell: text that isn't a date in the declared
format leaves the date out, and the row is unplaced. With no declared total, a next page
that adds no new job ends the read and is reported as where it stopped.

A page that isn't a job list fails the board, as does an Enterprise one without a total.
A Business Edition results page without a total is known by the container its rows sit
in, which an empty list keeps and the site's other pages don't have.

Descriptions (`describe`): an Enterprise job page has no JobPosting data, and only some
Business Edition tenants' do (CATSA's; not Canadian Nuclear Laboratories'), so both
products' descriptions come from the page's own markup. An Enterprise job page (jobdetail.ftl) carries
the posting in its `initialHistory` field, in jobsearch.ajax's encoding but with each
segment's `!$!` written `!%24!`. The posting is the segment before the one declaring
descRequisition.size, and its description is that record's rich-text fields (marked
`!*!`): the role, then its qualifications. Plain-text fields such as a benefits blurb
are left out, since they can't be told from the section's other columns; so is the
equal-opportunity callout after the metadata, which is the page's, not the posting's. A
tenant can send its job pages to a site of its own (Arup: jobs.arup.com), so a page
without `initialHistory` is read for a JobPosting, else for a `job_description` div, as
Arup's site marks it. A Business Edition job page (viewRequisition) holds the
description in its `cwsJobDescription` div.
"""

import html
import re
from datetime import datetime
from urllib.parse import parse_qs, unquote, urljoin, urlparse

from adapters.common import (BROWSER_UA, element_text, fill_blank_fields, has_class, HTTP,
                             job_page_html, latest_total, ld_description, ld_location,
                             ld_posting, name_from_slug, new_session, polite_sleep,
                             report_read, sections_text, TIMEOUT)
from adapters.record import is_blank, make_job

# The career section's own list call. Unlike the REST job board it needs no portal
# number, and it still answers when the section's search page redirects elsewhere.
_AJAX_FORM = {
    "ftlpageid": "reqListBasicPage",
    "ftlinterfaceid": "requisitionListInterface",
    "ftlcompid": "validateTimeZoneId",
    "jsfCmdId": "validateTimeZoneId",
    "ftlcompclass": "InitTimeZoneAction",
    "ftlcallback": "ftlx_initTimeZoneAction_callback",
    "ftlajaxid": "ftlx1",
    "tz": "GMT+00:00",
    "lang": "en",
}
_SEGMENT, _FIELD = "!$!", "!|!"
_BOOL = ("true", "false")
_ID_RUN = 9  # id, title, id, title, id x5: how every job's fields open
# Posting-date column formats seen across sections (lang=en).
_DATE_FORMATS = ("%d-%b-%y", "%b %d, %Y", "%d %b %Y", "%Y-%m-%d")
_SECTION_PATH = re.compile(r"/careersection/(?!iam/)([^/?#]+)/")  # iam: sign-in, not a section
# An Enterprise tenant is one label under taleo.net (www is Oracle's own site), so
# this never matches a Business Edition (*.tbe.taleo.net) link.
_TENANT_LINK = re.compile(r"//(?!www\.)([a-z0-9-]+\.taleo\.net)(/careersection/(?!iam/)([^/?#\s\"']+)/)?",
                          re.I)


def _decode(field):
    """Field text: %-escaped, with backslash-escaped punctuation ('%5C:' is ':')."""
    return re.sub(r"\\(.)", r"\1", unquote(field)).strip()


def _page(text):
    """(job records, metadata dict) from one jobsearch.ajax answer. The metadata
    segment is the key/value list that declares listRequisition.*; any other
    segment may hold jobs."""
    records, meta = [], None
    for seg in text.split(_SEGMENT):
        fields = seg.split(_FIELD)
        if "listRequisition.nbElements" in fields:
            meta = dict(zip(fields[0::2], fields[1::2]))
        else:
            records += _records(fields)
    return records, meta


def _records(fields):
    """Split a flat field run into jobs. Each section configures its own columns,
    so a job is found by the run it opens with: id, title, id, title, then the id
    five more times."""
    starts = [i for i in range(len(fields) - _ID_RUN + 1) if _opens_job(fields, i)]
    return [fields[s:e] for s, e in zip(starts, starts[1:] + [len(fields)])]


def _opens_job(fields, i):
    """Whether the id run starts at `i`. A posting with no id leaves all seven id
    fields empty; it needs a title then, to tell it from a run of empty columns."""
    jid, title = fields[i], fields[i + 1]
    if not (jid.isdigit() or (jid == "" and title and title not in _BOOL)):
        return False
    return (fields[i + 2] == jid and fields[i + 3] == title
            and all(f == jid for f in fields[i + 4:i + _ID_RUN]))


def _location(rest):
    """The location column, recognised by the group it opens: a flag saying whether
    the job is posted in more places, then tooltip, 'More...', tooltip, and the
    overflow list (', A, B'), which is appended. With the flag false the four
    are empty. A section that shows no location yields ""."""
    for i in range(len(rest) - 5):
        loc, flag, group = rest[i], rest[i + 1], rest[i + 2:i + 6]
        if not loc or loc in _BOOL:
            continue
        if flag == "false" and not any(group):
            return _decode(loc)
        if flag == "true" and group[3].startswith(","):
            extra = _decode(group[3]).lstrip(",").strip()
            return f"{_decode(loc)}, {extra}" if extra else _decode(loc)
    return ""


def _posted(rest):
    """The posting-date column, wherever the section placed it, as YYYY-MM-DD."""
    for field in rest:
        for fmt in _DATE_FORMATS:
            try:
                return datetime.strptime(field.strip(), fmt).date().isoformat()
            except ValueError:
                pass
    return ""


def _resolve_section(host):
    """The tenant's default career section: its section-less pages redirect into it."""
    r = HTTP.get(f"https://{host}/careersection/mysubmissions.ftl",
                 headers={"User-Agent": BROWSER_UA}, timeout=TIMEOUT, allow_redirects=False)
    m = _SECTION_PATH.search(r.headers.get("Location", ""))
    if not m:
        raise RuntimeError(f"Taleo {host}: no career section in the board URL, "
                           f"and the tenant redirects to none")
    return m.group(1)


def _fetch_enterprise(board, host, section, company):
    url = f"https://{host}/careersection/{section}/jobsearch.ajax"
    jobs, seen, page, total = [], set(), 1, None
    while True:
        r = HTTP.post(url, data={**_AJAX_FORM, "rlPager.currentPage": page},
                      headers={"User-Agent": BROWSER_UA}, timeout=TIMEOUT)
        r.raise_for_status()
        records, meta = _page(r.text)
        if meta is None:
            raise RuntimeError(f"Taleo {host}/{section}: page {page} has no job list")
        size = int(meta["listRequisition.size"])
        # A page past the end can declare 0, so an empty one keeps the total before it.
        total = latest_total(total, int(meta["listRequisition.nbElements"]), len(records))
        if size < 1:
            raise RuntimeError(f"Taleo {host}/{section}: page size {size}")
        if not records:
            break
        for rec in records:
            jid, rest = rec[0], rec[_ID_RUN:]
            job = make_job(
                board, f"taleo:{host}", jid, title=_decode(rec[1]), location=_location(rest),
                posted=_posted(rest),
                url=(f"https://{host}/careersection/{section}/jobdetail.ftl?job={jid}&lang=en"
                     if jid else ""),
                company=company)
            if job["id"] in seen:
                continue
            seen.add(job["id"])
            jobs.append(job)
        if page * size >= total:
            break
        page += 1
        polite_sleep(0.3)
    report_read(board, read=len(seen), total=total)
    return jobs


# Business Edition result rows. Each job link opens one row, read or not, and the row
# runs to the next job link: the link, its title up to its own </a>, the heading's
# </h4>, then one <div> per configured column, up to the </div> that closes the row's
# head. _TBE_LINK is looser than _TBE_ROW on purpose: the links it finds that _TBE_ROW
# can't read are the unreadable count.
_TBE_LINK = re.compile(r'<a [^>]*class="viewJobLink"')
_TBE_ROW = re.compile(r'<a href="([^"]*viewRequisition[^"]*)" class="viewJobLink">'
                      r'((?:(?!</a>).)*)</a>\s*</h4>(.*)', re.S)
_TBE_DIV_TAG = re.compile(r"<div\b[^>]*>|</div\s*>", re.I)
_COMMENT = re.compile(r"<!--.*?-->", re.S)
# Inline tags with text right against both sides, where dropping them would run a badge
# into the value. Punctuation that joins its neighbour ("River<b>, ON</b>", a date's
# slashes) needs no space.
_TBE_INLINE_TAGS = re.compile(r"(?<=[^\s>(/-])(?:<[^>]+>)+(?=[^\s<,;:.)/-])")
# Markup that never parts text: a comment, or a place where a long word may wrap.
_TBE_NO_BREAK = re.compile(r"<!--.*?-->|<wbr\b[^>]*>", re.S | re.I)
# What marks a column's cell, among whatever other attributes it has. A badge or icon
# wrapper is a <div> without one.
_TBE_CELL_TAG = re.compile(r'\stabindex\s*=', re.I)
_TBE_NEXT = re.compile(r'<a href="([^"]+)" class="jscroll-next"')
_TBE_TOTAL = re.compile(r'class="oracletaleocwsv2-panel-number"[^>]*>\s*(\d+)')
# The results page's container, there even with no jobs in it. The class is matched whole:
# "...-accordion-group-head" is another element's.
_TBE_LIST = re.compile(r'<div\b[^>]*\sclass="(?:[^"]*\s)?oracletaleocwsv2-accordion-group[\s"]')
# The sort picker names the columns in display order; the first is the title.
_TBE_PICKER = re.compile(r'<select[^>]*class="[^"]*orderbyPicker[^"]*"[^>]*>(.*?)</select>', re.S)
_TBE_OPTION = re.compile(r"<option[^>]*>(.*?)</option>", re.S)
_TBE_DATE_FORMAT = re.compile(r"dateFormat:'([^']+)'")
# jQuery UI datepicker tokens -> strptime ('yy' is the four-digit year).
_JQ_DATE = {"dd": "%d", "d": "%d", "mm": "%m", "m": "%m", "MM": "%B", "M": "%b",
            "yy": "%Y", "y": "%y"}


def _is_business_edition(url):
    return urlparse(url).netloc.lower().endswith(".tbe.taleo.net")


def _text(fragment):
    return html.unescape(re.sub(r"<[^>]+>", "", fragment)).strip()


def _rows(page):
    """The page cut into result rows: each from one job link to the next, so a job
    link the row pattern can't read takes nothing from the rows around it."""
    starts = [m.start() for m in _TBE_LINK.finditer(page)]
    return [page[s:e] for s, e in zip(starts, starts[1:] + [len(page)])]


def _closes(div_tag):
    return div_tag.group(0).startswith("</")


def _inline_text(fragment):
    """`_text`, with a space where inline markup is all that parts two pieces of text."""
    return _text(_TBE_INLINE_TAGS.sub(" ", _TBE_NO_BREAK.sub("", fragment)))


def _cell_text(cell):
    """A cell's text, or None when some of it is in a <div> inside the cell, or such a
    <div> splits it in parts: nothing declares whether that text is the column's value or
    a badge beside it, even when it is the only text there."""
    parts, depth, pos = [], 0, 0
    for tag in _TBE_DIV_TAG.finditer(cell):
        parts.append((_inline_text(cell[pos:tag.start()]), depth))
        depth += -1 if _closes(tag) else 1
        pos = tag.end()
    parts.append((_inline_text(cell[pos:]), depth))
    parts = [(text, nested) for text, nested in parts if text]
    if len(parts) > 1 or any(nested for _, nested in parts):
        return None
    return parts[0][0] if parts else ""


def _cells(after_heading):
    """A row's column cells, as inner HTML: the complete <div>s beside its heading
    that are marked as cells, or all of them in a row that marks none. A
    <div> inside another is part of the outer one, and the first </div> closing none
    of them ends the row's head. Tags in a comment aren't markup."""
    after_heading = _COMMENT.sub("", after_heading)
    divs, open_tags = [], []
    for tag in _TBE_DIV_TAG.finditer(after_heading):
        if not _closes(tag):
            open_tags.append(tag)
        elif not open_tags:
            break
        else:
            start = open_tags.pop()
            if not open_tags:
                divs.append((start.group(0), after_heading[start.end():tag.start()]))
    cells = [inner for start, inner in divs if _TBE_CELL_TAG.search(start)]
    return cells or [inner for _, inner in divs]


def _columns(page):
    """(column count, location index, date index) for a row's cells, from the
    column names the page declares; an index is None where no such column is."""
    picker = _TBE_PICKER.search(page)
    names = [_text(o).lower() for o in _TBE_OPTION.findall(picker.group(1))][1:] if picker else []
    loc = next((i for i, n in enumerate(names) if "location" in n), None)
    date = next((i for i, n in enumerate(names) if "date" in n or "posted" in n), None)
    return len(names), loc, date


def _date_format(page):
    """The page's declared date format as a strptime pattern, or None."""
    m = _TBE_DATE_FORMAT.search(page)
    return re.sub(r"dd|d|mm|m|MM|M|yy|y", lambda t: _JQ_DATE[t.group(0)], m.group(1)) if m else None


def _parse_date(text, fmt):
    try:
        return datetime.strptime(text, fmt).date().isoformat() if fmt else ""
    except ValueError:
        return ""


# A job page's datePosted, which one site writes both ways: "2026-12-29 00:00:00.0" and
# "Tue Dec 29 00:00:00 GMT 2026" (CATSA).
_LD_DATES = ((re.compile(r"(\d{4}-\d{2}-\d{2})"), "%Y-%m-%d"),
             (re.compile(r"[A-Z][a-z]{2} ([A-Z][a-z]{2} \d{1,2}) [\d:]+ \S+ (\d{4})$"),
              "%b %d %Y"))


def _ld_date(value):
    """A JobPosting's datePosted as an ISO date, or "" when it isn't in a known form."""
    for pattern, fmt in _LD_DATES:
        m = pattern.match(value.strip()) if isinstance(value, str) else None
        if m:
            return _parse_date(" ".join(m.groups()), fmt)
    return ""


def _job_page_fields(sess, url):
    """Location and posting date from the job's own page. A failed fetch, or a page
    without JobPosting data, leaves them blank rather than sinking the board."""
    try:
        r = sess.get(url, timeout=TIMEOUT)
    except OSError:  # requests.RequestException is an OSError
        return {}
    if not r.ok:
        return {}
    posting = ld_posting(r.text)
    return {"location": ld_location(posting), "posted": _ld_date(posting.get("datePosted"))}


def _fetch_business(board, company):
    """A Business Edition career website. The search POST opens a session; each
    page then names the next one in its `jscroll-next` link, until none is left or one
    adds no new job."""
    url = board["url"]
    parsed = urlparse(url)
    host, query = parsed.netloc, parse_qs(parsed.query)
    pod = parsed.path.strip("/").split("/")[0]
    org, cws = (query.get(k, [""])[0] for k in ("org", "cws"))
    if not (pod and org and cws):
        raise ValueError(f"Taleo Business Edition URL needs a pod path, org and cws: {url}")
    sess = new_session()
    sess.headers["User-Agent"] = BROWSER_UA
    r = sess.post(f"https://{host}/{pod}/ats/careers/v2/searchResults?org={org}&cws={cws}",
                  data={"act": "search", "org": org, "cws": cws}, timeout=TIMEOUT)
    r.raise_for_status()
    total = _TBE_TOTAL.search(r.text)
    if not total and not _TBE_LIST.search(r.text):
        raise RuntimeError(f"Taleo {host} {org}: not a job list "
                           "(no job total and no results container)")
    total = int(total.group(1)) if total else None
    width, loc_col, date_col = _columns(r.text)  # fragment pages repeat neither
    date_fmt = _date_format(r.text)
    jobs, seen, unreadable = [], set(), 0
    with_page, misread = [], []  # jobs with a page of their own; jobs of an unplaced row
    page_no, stopped_at = 1, None
    while True:
        matches = [_TBE_ROW.match(row) for row in _rows(r.text)]
        unreadable += matches.count(None)
        added = 0
        for href, title, after_heading in (m.groups() for m in matches if m):
            cells = [_cell_text(c) for c in _cells(after_heading)]
            lined_up = len(cells) == width
            if not lined_up:  # guess nothing
                cells = [""] * width
            placed = lined_up and all(
                cells[i] is not None for i in (loc_col, date_col) if i is not None)
            cells = [c or "" for c in cells]  # an undeclared value is left out, alone
            date_text = cells[date_col] if date_col is not None else ""
            posted = _parse_date(date_text, date_fmt)
            if date_fmt and date_text and not posted:  # such as a date with a badge beside it
                placed = False
            href = html.unescape(href)
            rid = parse_qs(urlparse(href).query).get("rid", [""])[0]
            job = make_job(
                board, f"taleo:{host}:{org}", rid, title=_inline_text(title),
                location=cells[loc_col] if loc_col is not None else "",
                posted=posted,
                url=href if rid else "",  # without its rid the link opens no job
                company=company)
            if job["id"] in seen:
                continue
            seen.add(job["id"])
            added += 1
            jobs.append(job)
            if rid:
                with_page.append(job)
            if not placed:
                misread.append(job)
        nxt = _TBE_NEXT.search(r.text)
        if not added and total is None and (nxt or page_no > 1):
            stopped_at = page_no  # a link promised more jobs, and none came
        if not nxt or not added:
            break
        page_no += 1
        polite_sleep(0.3)
        r = sess.get(urljoin(f"https://{host}/", html.unescape(nxt.group(1))), timeout=TIMEOUT)
        r.raise_for_status()
    fill_blank_fields(board, with_page, ("location", "posted"),
                      lambda job: _job_page_fields(sess, job["url"]))
    unplaced = sum(is_blank(job["location"]) or is_blank(job["posted"]) for job in misread)
    report_read(board, read=len(seen) + unreadable, total=total, unreadable=unreadable,
                stopped_at=stopped_at, unplaced=unplaced)
    return jobs


def fetch_taleo(board):
    """Enterprise career sections, or a Business Edition career website when the
    board URL is on *.tbe.taleo.net."""
    if _is_business_edition(board["url"]):  # the URL carries pod, org and cws
        return _fetch_business(board, board.get("name", urlparse(board["url"]).netloc))
    parsed = urlparse(board["url"])
    host = board.get("host") or parsed.netloc
    company = board.get("name", host)
    m = _SECTION_PATH.search(parsed.path)
    section = board.get("section") or (m.group(1) if m else None) or _resolve_section(host)
    return _fetch_enterprise(board, host, section, company)


# A job page's initialHistory field: its segments are split by `!$!` written `!%24!`, and
# a field that opens `!*!` is rich text.
_HISTORY_INPUT = re.compile(r'<input\b[^>]*\bid="initialHistory"[^>]*>')
_VALUE = re.compile(r'\svalue="([^"]*)"')  # not data-value
_HISTORY_SEGMENT = re.compile(r"!(?:\$|%24)!")
_RICH = "!*!"


def _history_description(history):
    """The rich-text fields of the posting record in an initialHistory value, as plain
    text: the record is the segment before the one declaring descRequisition.size."""
    segments = [seg.split(_FIELD) for seg in _HISTORY_SEGMENT.split(history)]
    meta_at = next((i for i, fields in enumerate(segments)
                    if "descRequisition.size" in fields), 0)
    if not meta_at:  # no metadata, or nothing before it: no posting on the page
        return ""
    return sections_text(("", _decode(field[len(_RICH):]))
                         for field in segments[meta_at - 1] if field.startswith(_RICH))


def describe(job, board):
    """The job's description from its page (module docstring), or "" for a page
    without one (an unknown job number gets such a page). Raises when the page fails."""
    page = job_page_html(job, board)
    if _is_business_edition(board["url"]):
        return element_text(page, lambda tag, attrs: attrs.get("name") == "cwsJobDescription")
    field = _HISTORY_INPUT.search(page)
    value = _VALUE.search(field.group(0)) if field else None
    if value:
        return _history_description(html.unescape(value.group(1)))
    return ld_description(page) or element_text(
        page, lambda tag, attrs: has_class(attrs, "job_description"))


def probe_entry(url, page_html, slug, on_ats):
    """A careers page in front of the tenant pins the tenant `host`, and the career
    section it links, if any; otherwise the adapter asks the tenant for its default.
    A Business Edition URL needs no pin, but its host is a pod shared by many
    companies, so the name is guessed from its org."""
    if _is_business_edition(url):
        org = parse_qs(urlparse(url).query).get("org", [""])[0]
        return {"name": name_from_slug(org)} if org else {}
    fields = {}
    links = list(_TENANT_LINK.finditer(page_html or ""))
    if not on_ats and links:
        fields["host"] = links[0].group(1).lower()
    if not _SECTION_PATH.search(urlparse(url).path):
        section = next((m.group(3) for m in links if m.group(3)), None)
        if section:
            fields["section"] = section
    return fields
