# Job Watch

Job aggregators rank listings by their own algorithms and lag hours behind a company's
career page. jobwatch polls each company's applicant tracking system (ATS) board and
prints the postings that pass your filters and appeared since your last run. It runs in
a terminal, with no accounts and no database.

Reads public career board APIs for personal use. This is a personal project, not
intended or supported for general use. It deliberately paces its requests to each site.

## Supported platforms

You tag each board in `config.json` with its platform's `type`. Give `probe.py` a careers
page URL and it detects the platform and writes the `type` for you.

| Platform | `type` | Platform | `type` |
|----------|--------|----------|--------|
| Workday | `workday` | Greenhouse | `greenhouse` |
| Lever | `lever` | Ashby | `ashby` |
| Phenom | `phenom` | SAP SuccessFactors | `successfactors` |
| Oracle HCM | `oracle` | Radancy (TalentBrew) | `radancy` |
| SmartRecruiters | `smartrecruiters` | BambooHR | `bamboohr` |
| Rippling | `rippling` | RippleMatch | `ripplematch` |
| UKG Pro (UltiPro) | `ukg` | Dayforce | `dayforce` |
| iCIMS | `icims` | JazzHR | `jazzhr` |
| Jobvite | `jobvite` | Eightfold | `eightfold` |
| Avature | `avature` | Gem | `gem` |
| Workable | `workable` | Yello | `yello` |
| Zoho Recruit | `zohorecruit` | ADP Workforce Now | `adp` |
| Oracle Taleo | `taleo` | Teamtailor | `teamtailor` |
| Recruitee | `recruitee` | Pinpoint | `pinpoint` |

## Quickstart

You need Python 3 and `requests`.

```bash
cp config.example.json config.json      # then edit your filters
python3 jobwatch.py                     # poll every board, print new matches
python3 probe.py <careers-url> --add    # detect a board's platform and add it
python3 probe.py --file <file> --add    # add every URL in a file (Markdown works)
```

Your first run lists all current matches. After that you see postings added since the
run before. A posting with a matching title but no location is listed too, marked
`[location unknown]`.

## Guide

[GUIDE.md](GUIDE.md) covers the rest: choosing boards with `--board`, `--type` and
`--raw`, checking a code change on live boards with `snapshot.py`, the filter rules,
pinning a display name in probe, running on a schedule, and writing an adapter for a new
platform.
