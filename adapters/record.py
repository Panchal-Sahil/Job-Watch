"""Job records: the one place that handles nulls, blanks and ids.

An adapter passes a site's JSON through `drop_nulls`, builds every job with
`make_job`, and joins the parts of a location with `join_places`. `is_blank` is what
the whole program means by a blank location. The board fetch function runs `check_job`
on every job an adapter returns.
"""

JOB_FIELDS = ("id", "title", "location", "posted", "url", "company")


def _is_empty_entry(value):
    """Whether a list entry holds nothing: null, "", [] or false. Not 0, which can be
    an id, and not {}, which is a posting with no fields."""
    return value is None or value is False or value == "" or value == []


def drop_nulls(data):
    """Decoded JSON without its null object keys, so a null and a missing key read the
    same, and without its empty list entries (null, "", [] or false), so a list of
    objects holds no stand-in for one. Returns a copy.

    An object field sent as "", [] or false stays: read it with `x.get(key) or {}`. A
    list can come back shorter than the site sent it, so don't read it by position.

    For what a site sent: `drop_nulls(resp.json())`, or `drop_nulls(json.loads(blob))`
    for JSON embedded in a page. Not for JSON that is sent back to a site, which has
    to go back as it came."""
    if isinstance(data, dict):
        return {k: drop_nulls(v) for k, v in data.items() if v is not None}
    if isinstance(data, list):
        return [v for v in map(drop_nulls, data) if not _is_empty_entry(v)]
    return data


def _text(value):
    """`value` as trimmed text. None, False and an empty list or object are "": a site
    can send any of them for text it doesn't have. The number 0 is "0"."""
    if value is None or value is False or value == [] or value == {}:
        return ""
    return str(value).strip()


def is_blank(value):
    """Whether `value` has no text: empty, whitespace-only, None, False or an empty
    list or object. The number 0 isn't blank: it can be an id."""
    return not _text(value)


def join_places(separator, places):
    """The non-blank `places`, trimmed and joined, so a blank one leaves no separator."""
    return separator.join(_text(p) for p in places if not is_blank(p))


def make_job(board, prefix, site_id, *, title, location="", posted="", url="", company=""):
    """One job in the six-key shape every adapter returns, all trimmed strings.

    The id is `<prefix>:<site_id>`, with `site_id` kept exactly as the site gave it:
    ids are the memory in seen.json. `prefix` is the adapter's choice. Pass None (or a
    blank) when the posting has no id: it is then keyed on its title and location, so
    pass the location the site listed and do any lookup afterwards, where it can't move
    the id. A missing `url` becomes the board's."""
    title, location = _text(title), _text(location)
    key = f"{title}|{location}" if is_blank(site_id) else site_id
    return {
        "id": f"{prefix}:{key}",
        "title": title,
        "location": location,
        "posted": _text(posted),
        "url": _text(url) or _text(board.get("url")),
        "company": _text(company),
    }


def check_job(job):
    """Raise a ValueError naming the bad field unless `job` is a valid job record:
    exactly the JOB_FIELDS, all strings, and an id that isn't blank. Any other field
    may be blank."""
    if not isinstance(job, dict):
        raise ValueError(f"bad job record {job!r}: {type(job).__name__}, not a dict")
    where = f"bad job record {job.get('id')!r}"
    for field in JOB_FIELDS:
        if field not in job:
            raise ValueError(f"{where}: missing field {field!r}")
    for field, value in job.items():
        if field not in JOB_FIELDS:
            raise ValueError(f"{where}: unknown field {field!r}")
        if not isinstance(value, str):
            raise ValueError(f"{where}: field {field!r} is {type(value).__name__}, not a string")
    if is_blank(job["id"]):
        raise ValueError(f"{where}: field 'id' is blank")
