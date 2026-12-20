"""The shared fault test's parts: every registered adapter, run offline through the
board fetch function with one field of its site's response missing (stdlib only).

Each adapter supplies one `Sample` in SAMPLES. `lost_postings` knocks its fields out
one at a time and reports what that cost the board; tests/test_faults.py runs it.
"""

import contextlib
import copy
import sys
from dataclasses import dataclass
from unittest import mock

import jobwatch
from adapters import common
from tests import fakehttp

CONFIG = {"request_delay_scale": 0, "workday_pod_limit": 1}


def fetch_offline(board, rules):
    """make_fetcher's fetch_board on one board, with `rules` (see FakeRequests) as its
    site. Returns the BoardResult. make_fetcher's process-wide knobs are put back."""
    module = sys.modules[jobwatch.ADAPTERS[board["type"]].__module__]
    with contextlib.ExitStack() as stack:
        for owner, knob in ((common, "DELAY_SCALE"), (jobwatch.workday_mod, "POD_LIMIT")):
            stack.enter_context(mock.patch.object(owner, knob, getattr(owner, knob)))
        stack.enter_context(fakehttp.offline(module, rules))
        return jobwatch.make_fetcher(CONFIG)(board)


@dataclass
class Sample:
    """One small valid response for an adapter: at least two postings, each with every
    field the adapter reads, all on one page and listed in the order the adapter
    returns them.

    `payload` is the response as data and `serve(payload)` the FakeRequests rules that
    answer with it. `rows` is the path to the list of postings inside `payload`, e.g.
    ("data", "jobs"). For JSON, leave `empty` as None: each value and list entry is
    nulled in turn. For HTML or XML, make `payload` the fields that `serve` renders
    into the page and set `empty=""`: each field is left empty in turn."""
    board: dict
    payload: object
    rows: tuple
    serve: object
    empty: object = None

    def faults(self):
        """(path, payload with that path knocked out) for every field. The list of
        postings and whatever encloses it stay: losing those is a real failure."""
        for path in _paths(self.payload):
            if path == self.rows[:len(path)]:
                continue
            broken = copy.deepcopy(self.payload)
            parent = broken
            for step in path[:-1]:
                parent = parent[step]
            if self.empty is not None and isinstance(parent[path[-1]], (dict, list)):
                continue
            parent[path[-1]] = self.empty
            yield path, broken

    def row_of(self, path):
        """The index of the posting `path` is in, or None when it's outside them all."""
        n = len(self.rows)
        return path[n] if len(path) > n and path[:n] == self.rows else None


def _paths(node, path=()):
    """Every path below `node`, containers included."""
    children = (node.items() if isinstance(node, dict)
                else enumerate(node) if isinstance(node, list) else ())
    for key, child in children:
        yield path + (key,)
        yield from _paths(child, path + (key,))


def lost_postings(sample):
    """What each fault cost the board, as messages; [] when nothing it shouldn't. A
    fault may change its own posting, but not fail the board or touch another one."""
    whole = fetch_offline(sample.board, sample.serve(sample.payload))
    rows = sample.payload
    for step in sample.rows:
        rows = rows[step]
    if whole.error or len(rows) < 2 or len(whole.jobs) != len(rows):
        return [f"not a valid sample: {len(rows)} postings gave {len(whole.jobs)} jobs, "
                f"error {whole.error}"]

    lost = []
    for path, broken in sample.faults():
        result = fetch_offline(sample.board, sample.serve(broken))
        row = sample.row_of(path)
        if result.error:
            lost.append(f"{path}: board failed: {result.error}")
        elif row is None:
            # Outside the postings a field can feed them all (a company name), so only
            # their ids have to hold.
            gone = {j["id"] for j in whole.jobs} - {j["id"] for j in result.jobs}
            lost += [f"{path}: lost {i}" for i in sorted(gone)]
        else:
            lost += [f"{path}: lost or changed {j['id']}" for i, j in enumerate(whole.jobs)
                     if i != row and j not in result.jobs]
    return lost


def unaccounted(adapters, samples, not_moved):
    """What's wrong with the bookkeeping, as messages: each registered type needs a
    sample or a place on the not-moved list, and only one of the two."""
    problems = [f"{t}: registered with no sample in SAMPLES"
                for t in adapters if t not in samples and t not in not_moved]
    problems += [f"{t}: has a sample, so take it off NOT_MOVED"
                 for t in samples if t in not_moved]
    problems += [f"{t}: not a registered type"
                 for t in [*samples, *not_moved] if t not in adapters]
    return problems


def adp_rules(payload):
    """Serve `payload` as ADP does: 20 rows a page from a 1-based `$skip`."""
    def page(url, **kw):
        skip = int(url.rsplit("$skip=", 1)[1])
        rows = payload["jobRequisitions"][skip - 1:skip + 19]
        return fakehttp.jresp(payload={**payload, "jobRequisitions": rows})
    return [("GET", "job-requisitions", page)]


def _adp():
    def req(n, title, places):
        return {"itemID": f"item-{n}", "requisitionTitle": title,
                "postDate": "2026-12-03T16:48:00",
                "customFieldGroup": {"stringFields": [
                    {"nameCode": {"codeValue": "CareerCenterRefId"}, "stringValue": "x"},
                    {"nameCode": {"codeValue": "ExternalJobID"}, "stringValue": f"60000{n}"}]},
                "requisitionLocations": [{"nameCode": {"shortName": p}} for p in places]}

    return Sample(
        board={"name": "Acme", "type": "adp", "cid": "c1", "url": "https://acme.com/careers"},
        payload={"jobRequisitions": [req(1, "Dev Intern", ["Toronto, ON, CA", "Remote, CA"]),
                                     req(2, "QA Intern", ["Ottawa, ON, CA", "Remote, CA"])],
                 "meta": {"startSequence": 1, "totalNumber": 2}},
        rows=("jobRequisitions",), serve=adp_rules)


SAMPLES = {
    "adp": _adp(),
}

# Types not on adapters/record.py yet. Moving one means deleting its line here and
# giving it a sample above; a new adapter starts with a sample and never goes here.
NOT_MOVED = {
    "ashby", "bamboohr", "gem", "greenhouse", "lever", "pinpoint", "recruitee",
    "rippling", "workable",                                                   # #101
    "jazzhr", "jobvite", "avature", "radancy", "teamtailor", "yello", "zohorecruit",  # #102
    "dayforce", "oracle", "ripplematch", "smartrecruiters", "ukg",            # #103
    "eightfold", "icims", "phenom",                                           # #104
    "successfactors", "taleo",                                                # #105
    "workday",                                                                # #106
}
