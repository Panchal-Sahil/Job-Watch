# Job Watch

Job aggregators rank by algorithm and lag hours behind a company's own career page.
jobwatch polls each company's applicant tracking system (ATS) board, applies
your filters, and prints the postings that appeared since your last run. It runs in a
terminal, with no accounts and no database.

Reads public career board APIs for personal use.

## Supported platforms

Each board in `config.json` names its platform with a `type`. `probe.py` detects the
platform from a careers page URL and writes the `type` for you.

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

The first run prints every current match; after that, jobwatch shows you only new
postings.

## Guide

[GUIDE.md](GUIDE.md) covers the rest: choosing boards with `--board`, `--type` and
`--raw`, before/after snapshots with `snapshot.py`, the filter rules, pinning a display
name in probe, running on a schedule, and writing an adapter for a new platform.
