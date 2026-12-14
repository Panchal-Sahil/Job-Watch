"""Oracle Taleo ATS adapter. Enterprise career sections (<tenant>.taleo.net/careersection)."""

import re
from datetime import datetime
from urllib.parse import unquote, urlparse

from adapters.common import BROWSER_UA, HTTP, polite_sleep, TIMEOUT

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
# An Enterprise tenant is one label under taleo.net (www is Oracle's own site);
# Business Edition is *.tbe.taleo.net.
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
    starts = [i for i in range(len(fields) - _ID_RUN + 1)
              if fields[i].isdigit() and fields[i + 2] == fields[i]
              and fields[i + 1] == fields[i + 3]
              and all(f == fields[i] for f in fields[i + 4:i + _ID_RUN])]
    return [fields[s:e] for s, e in zip(starts, starts[1:] + [len(fields)])]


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


def _fetch_enterprise(host, section, company):
    url = f"https://{host}/careersection/{section}/jobsearch.ajax"
    jobs, seen, page = [], set(), 1
    while True:
        r = HTTP.post(url, data={**_AJAX_FORM, "rlPager.currentPage": page},
                      headers={"User-Agent": BROWSER_UA}, timeout=TIMEOUT)
        r.raise_for_status()
        records, meta = _page(r.text)
        if meta is None:
            raise RuntimeError(f"Taleo {host}/{section}: page {page} has no job list")
        size, total = int(meta["listRequisition.size"]), int(meta["listRequisition.nbElements"])
        if size < 1:
            raise RuntimeError(f"Taleo {host}/{section}: page size {size}")
        if not records:
            if total and (page - 1) * size < total:  # past the end only if it shrank
                raise RuntimeError(f"Taleo {host}/{section}: page {page} has no jobs")
            break
        for rec in records:
            jid, rest = rec[0], rec[_ID_RUN:]
            if jid in seen:
                continue
            seen.add(jid)
            jobs.append({
                "id": f"taleo:{host}:{jid}",
                "title": _decode(rec[1]),
                "location": _location(rest),
                "posted": _posted(rest),
                "url": f"https://{host}/careersection/{section}/jobdetail.ftl?job={jid}&lang=en",
                "company": company,
            })
        if page * size >= total:
            break
        page += 1
        polite_sleep(0.3)
    if len(jobs) < total:
        raise RuntimeError(f"Taleo {host}/{section}: {len(jobs)} of {total} jobs")
    return jobs


def fetch_taleo(board):
    """Enterprise career sections. Business Edition boards (*.tbe.taleo.net) are
    refused by name until that path is added beside _fetch_enterprise."""
    parsed = urlparse(board["url"])
    host = board.get("host") or parsed.netloc
    if host.endswith(".tbe.taleo.net"):
        raise ValueError(f"Taleo Business Edition is not supported yet: {board['url']}")
    company = board.get("name", host)
    m = _SECTION_PATH.search(parsed.path)
    section = board.get("section") or (m.group(1) if m else None) or _resolve_section(host)
    return _fetch_enterprise(host, section, company)


def probe_entry(url, page_html, slug, on_ats):
    """A careers page in front of the tenant pins the tenant `host`, and the career
    section it links, if any; otherwise the adapter asks the tenant for its default."""
    fields = {}
    links = list(_TENANT_LINK.finditer(page_html or ""))
    if not on_ats and links:
        fields["host"] = links[0].group(1).lower()
    if not _SECTION_PATH.search(urlparse(url).path):
        section = next((m.group(3) for m in links if m.group(3)), None)
        if section:
            fields["section"] = section
    return fields
