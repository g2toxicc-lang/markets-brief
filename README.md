# Markets Brief

A daily markets news dashboard: WSJ, Bloomberg and NYT plus free outlets, sorted into public markets,
private markets, alternatives, private equity, private credit and real estate, with commentary from
BofA, Morgan Stanley, Goldman Sachs, JPMorgan, Blackstone and BlackRock.

Rebuilt several times a day by a GitHub Actions job (`.github/workflows/build.yml`) running `build.py`,
which keeps a 7-day archive in `archive.json`. Headlines link to the original publishers.
