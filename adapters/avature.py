"""Avature ATS adapter (HTML-scraped).

Avature powers vanity career portals (e.g. jobs.siemens.com, emplois.bnc.ca,
jobs.ea.com). There is no public JSON API; jobs come from the HTML listing pages.

Two page templates appear across Avature portals:
  - "article": <article class="article article--result"> with list-item-* spans,
    or, when those are absent, the location in the header subtitle (either one
    "Country · State · City" span, or labelled "City:" / "Country:" <p> fields)
  - "table": <tr> rows with <a data-map="job-detail-link">

Pagination follows the "Next" link (paginationNextLink) in the HTML using
either folderOffset/folderRecordsPerPage or jobOffset/jobRecordsPerPage params.

The board 'url' is the full search URL with any pre-configured filter params
(e.g. early-career category filters) already baked in; those filters apply
server-side. There is no keyword search: `query` is ignored. A first page with no
jobs that isn't a job listing at all (a login or application portal) raises,
so the board shows as failed instead of silently empty.

The read is reported (common.report_read), counting postings by the portal's own job
number (its id field, or the end of its link; with neither, by title and location):
unlike Workday's, no two postings share one. The portal declares no job total, so
the report only says whether the page limit (_PAGE_CAP) stopped the read with a Next
link left, and how many results had no title link to read a job from.

The job page carries no JobPosting data. It lays the posting out in `article--details`
articles of fields: an article with a labelled field is metadata (job id, worker type,
and sometimes an unlabelled locations line beside them), and one with no label at all
is the description. `describe` reads each of those whole, its heading included. A
portal that writes its labels into the text ("Location: Taiwan", lululemon; National
Bank's "Location(s): Quebec" article) can't be told apart that way, so its lines lead
the description: they are still the posting's own (2026-12-21). No portal seen had a
JobPosting.
"""

import re
from html import unescape
from urllib.parse import urljoin, urlparse

from adapters.common import (BROWSER_UA, elements_html, has_class, HTTP, job_page_html,
                             report_read, sections_text, TIMEOUT)
from adapters.record import is_blank, join_places, make_job

# Pages read at most, so a portal whose Next link never runs out can't loop forever.
_PAGE_CAP = 200

_ART_RE = re.compile(
    r'<article[^>]*article--result[^>]*>(.*?)</article>', re.DOTALL
)
# An empty link or title still matches: skipping it would read the article's next link.
_TITLE_RE = re.compile(
    r'article__header__text__title[^>]*>.*?href="([^"]*)"[^>]*>([^<]*)',
    re.DOTALL,
)
_CITY_RE = re.compile(r'list-item-jobCity[^>]*>([^<]+)')
_STATE_RE = re.compile(r'list-item-jobState[^>]*>([^<]+)')
_COUNTRY_RE = re.compile(r'list-item-jobCountry[^>]*>([^<]+)')
_LOC_PLAIN_RE = re.compile(r'list-item-location[^>]*>([^<]+)')
_ID_RE = re.compile(r'list-item-(?:job)?[Ii]d[^>]*>[^<]*?(\d{3,})')

_SUBTITLE_RE = re.compile(
    r'article__header__text__subtitle[^>]*>(.*?)</div>', re.DOTALL
)
_LABELLED_RE = re.compile(
    r'<p[^>]*>\s*<span[^>]*>([^<]*?):?\s*</span>(.*?)</p>', re.DOTALL
)
# Labels are matched whole, per "/"-separated part ("State/Province"), so a
# field like "Job Location Type" is not read as a location.
_LOC_LABELS = {"city", "state", "province", "country", "location"}
_SPAN_RE = re.compile(r'<span[^>]*>([^<]*)</span>')
# A span that is only a reference number: "Ref #20041997", "Req 12345", "Job ID: 1234".
_JOB_REF_RE = re.compile(r'^[A-Za-z .:#]*\d{3,}$')
_DOT_SEP_RE = re.compile(r'\s*\u00b7\s*')
_TAG_RE = re.compile(r'<[^>]+>')
_WS_RE = re.compile(r'\s+')

_ROW_RE = re.compile(r'<tr[^>]*>(.*?)</tr>', re.DOTALL)
_ROW_LINK_RE = re.compile(
    r'<a[^>]+data-map="job-detail-link"[^>]+href="([^"]*)"[^>]*>([^<]*)'
)
_ROW_LOC_RE = re.compile(r'<td[^>]*>\s*([^<\n]*?)\s*</td>')

_NEXT_RE = re.compile(r'paginationNextLink.*?href="([^"]+)"', re.DOTALL)

_PORTAL_META_RE = re.compile(r'<meta name="avature\.portal\.(\w+)" content(?:="([^"]*)")?')


def _text(fragment):
    """HTML fragment -> plain text: tags dropped, entities decoded, whitespace collapsed."""
    return _WS_RE.sub(' ', unescape(_TAG_RE.sub(' ', fragment))).strip()


def _is_location_label(label):
    return all(part.strip().lower() in _LOC_LABELS for part in label.split('/'))


def _subtitle_location(body):
    """Location from the header subtitle: labelled location fields joined with
    ", " if any, else the unlabelled spans that aren't a reference number
    ("Ref #123"), "·" turned into ", " and several spans joined with "; "."""
    m = _SUBTITLE_RE.search(body)
    if not m:
        return ""
    subtitle = m.group(1)
    labelled = [_text(value) for label, value in _LABELLED_RE.findall(subtitle)
                if _is_location_label(label)]
    if any(labelled):
        return ', '.join(p for p in labelled if p)
    spans = (_text(s) for s in _SPAN_RE.findall(_LABELLED_RE.sub('', subtitle)))
    return '; '.join(_DOT_SEP_RE.sub(', ', s) for s in spans
                     if s and not _JOB_REF_RE.match(s))


def _id_from_url(url):
    """The last part of a posting's path (/JobDetail/<title>/<id>), or None when it has
    no digit: the site left the id out, and that part is a page or a title."""
    last = url.rstrip('/').split('?')[0].split('/')[-1]
    return last if re.search(r'\d', last) else None


def _parse_articles(html, host, company, board):
    """(jobs, unreadable): the page's results, and how many had no title link."""
    jobs, unreadable = [], 0
    for m in _ART_RE.finditer(html):
        body = m.group(1)
        title_m = _TITLE_RE.search(body)
        if not title_m:
            unreadable += 1
            continue
        url = unescape(title_m.group(1))

        field_matches = (field.search(body) for field in (_CITY_RE, _STATE_RE, _COUNTRY_RE))
        location = join_places(', ', (unescape(place.group(1)) for place in field_matches if place))
        if is_blank(location):
            loc_m = _LOC_PLAIN_RE.search(body)
            location = unescape(loc_m.group(1)) if loc_m else ""
        if is_blank(location):
            location = _subtitle_location(body)

        id_m = _ID_RE.search(body)
        jobs.append(make_job(
            board, f"avature:{host}", id_m.group(1) if id_m else _id_from_url(url),
            title=unescape(title_m.group(2)),
            location=location,
            url=url,
            company=company,
        ))
    return jobs, unreadable


def _parse_rows(html, host, company, board):
    jobs = []
    for m in _ROW_RE.finditer(html):
        body = m.group(1)
        link_m = _ROW_LINK_RE.search(body)
        if not link_m:
            continue
        url = unescape(link_m.group(1))
        loc_m = _ROW_LOC_RE.search(body)
        jobs.append(make_job(
            board, f"avature:{host}", _id_from_url(url),
            title=unescape(link_m.group(2)),
            location=unescape(loc_m.group(1)) if loc_m else "",
            url=url,
            company=company,
        ))
    return jobs


def _require_listing(html, url):
    """Raise if a first page that parsed no jobs isn't a job listing at all.

    Some boards point at an Avature portal with no job search (McKinsey's
    jobs.mckinsey.com is a "Careers Legacy" application portal), and reading
    them as an empty board would hide that the board can't be fetched. A
    listing declares itself by its results container or, when a search finds
    nothing and that container is dropped, by its portal page meta."""
    if 'section__content__results' in html:
        return
    meta = {k: unescape(v) for k, v in _PORTAL_META_RE.findall(html)}
    if meta.get('page', '').lower() == 'searchjobs':
        return
    raise RuntimeError(
        f"no job listing at {url} (Avature portal "
        f"{meta.get('name', '?')!r}, path {meta.get('urlPath', '?')!r})")


def fetch_avature(board):
    """Avature vanity portal (HTML-scraped, article and table templates)."""
    url = board["url"]
    host = urlparse(url).netloc
    company = board.get("name", host)
    seen_ids = set()
    jobs = []
    page_url = url
    unreadable, limit = 0, False

    for page_no in range(_PAGE_CAP):
        r = HTTP.get(page_url, headers={"User-Agent": BROWSER_UA}, timeout=TIMEOUT)
        r.raise_for_status()
        html = r.text

        if "article--result" in html:
            page_jobs, garbled = _parse_articles(html, host, company, board)
            unreadable += garbled
        else:
            # A <tr> without a job link is a header row, not a posting.
            page_jobs = _parse_rows(html, host, company, board)

        if page_no == 0 and not page_jobs:
            _require_listing(html, url)

        for job in page_jobs:
            if job["id"] not in seen_ids:
                seen_ids.add(job["id"])
                jobs.append(job)

        next_m = _NEXT_RE.search(html)
        if not next_m:
            break
        page_url = urljoin(url, unescape(next_m.group(1)))
    else:
        limit = True  # the cap stopped it with a Next link left

    report_read(board, read=len(seen_ids) + unreadable, total=None, unreadable=unreadable,
                limit=limit)
    return jobs


def _has_label(article):
    return bool(elements_html(article, lambda tag, attrs: has_class(
        attrs, "article__content__view__field__label")))


def describe(job, board):
    """The job's description: the page's unlabelled `article--details` articles (module
    docstring) as plain text, or "" for a page with none. Raises when the page fails
    (an unknown posting answers 403)."""
    articles = elements_html(job_page_html(job, board),
                             lambda tag, attrs: has_class(attrs, "article--details"))
    return sections_text(("", article) for article in articles if not _has_label(article))
