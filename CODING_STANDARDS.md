# Coding standards

These are the rules a reviewer checks a change against. Rules a machine can check live
in `tests/test_standards.py` instead, so the test suite enforces them:

- Runtime code imports only the standard library plus `requests` (and `urllib3`, which
  installs with `requests`).
- Tests import only the standard library, so the suite runs under `unittest` with no
  extra install.

## Judgement rules

- **A blank or missing field is a coverage variant.** When an adapter returns an empty
  location or posting date, or a board fails to fetch, assume the page or API is using a
  shape the adapter hasn't seen yet. Resolve it at runtime from what that page or API
  declares (its embedded config, its API response, its own links), so one adapter keeps
  working across every variant of the template.
- **A new data source is a last-resort fallback.** Read it only for jobs that came back
  without a value. Jobs that already had a value come out of the adapter unchanged.
- **Every fixed variant gets an offline regression test.** Reproduce the variant through
  the fake HTTP layer in `tests/fakehttp.py`, and check the field the fix recovers, so the
  test runs with no network.
- **Resolve a condition up front.** When the right request depends on something the
  server decides (a host, a page size, a session cookie), find that out first and build
  the request from it. That way the code relies on what the server declares, and its
  error-handling paths stay reserved for real failures.

## Ticket conventions

Tickets link here instead of repeating these.

- **Verify live with `python3 snapshot.py --compare`**, with `--type` and `--board` to pick
  the boards, in place of a scratch script. It fetches each board with the code of
  `origin/main` (or another commit you name) and with the checkout's, both through
  `make_fetcher(config)`, so with the knobs and defaults a real run uses, and prints what
  differs. Run `git fetch origin` first. It reads boards from `config.json`; for one that
  isn't there yet, call `make_fetcher(config)` from a scratch script kept outside the repo.
- **Leave `seen.json` as you found it.** It is the user's record of which jobs they have
  already been shown.
- **Ask before editing `config.json`.** It is the live board list. `probe.py --add` is the
  way to add boards.
