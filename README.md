# arXiv Math Weekly Exponentials

This workspace downloads arXiv metadata, builds weekly math subcategory counts,
fits sequential two-exponential models, and serves a static Plotly site.

Weekly bins start on Monday, which avoids the daily arXiv announcement hump.
The current partial week is skipped.

Counts include primary and cross-listed math categories. Official aliases are
normalized before filtering: `math-ph` to `math.MP`, `cs.IT` to `math.IT`,
`stat.TH` to `math.ST`, and `cs.NA` to `math.NA`. Each paper contributes once
to each matching category and once to All math, so category totals overlap.
The API queries explicitly cover these aliases because a math wildcard alone
can miss alias-only papers. This also prevents Information Theory from being
silently replaced with zeros when the API returns `cs.IT` instead of `math.IT`.

The November 2026 alias repair rebuilt the existing chart range from validated
metadata snapshots reconciled with current arXiv OAI-PMH records. The source
versions, date range, and aggregate counts are recorded in
`site/exponentials/data/backfill-provenance.json`.

## Setup

```bash
uv venv .venv
uv pip install --python .venv/bin/python -r requirements.txt
curl -L --fail --continue-at - --output data/arxiv-metadata.json \
  'https://huggingface.co/datasets/labofsahil/arXiv-metadata-Dataset/resolve/main/arxiv-metadata.json?download=true'
```

The site builder writes `site/exponentials/data/series.json`, which contains
weekly counts and precomputed fit coefficients for every math subcategory.

## GitHub Pages deployment

The static site is deployed from `site/exponentials/` by GitHub Actions. The
published project Pages path is `/exponentials/`:

- GitHub project Pages: `https://<owner>.github.io/<repo>/exponentials/`
- Custom domain, if configured in the repository Pages settings:
  `https://<domain>/exponentials/`

The site uses one stable generated seed artifact:

- `site/exponentials/data/series.json`

Refresh it locally with:

```bash
.venv/bin/python scripts/build_exponentials_site.py
```

The builder scans the metadata snapshot, refreshes recent complete weeks from
the arXiv API, and reruns the sequential fit: first a slow exponential, then a
fast exponential on the residual. It intentionally skips the current partial
week. Recent complete weeks are re-fetched to absorb arXiv API lag. Fits use
500 smart random starts per stage.

The GitHub Action in `.github/workflows/refresh-arxiv-plots.yml` runs on push,
manually, and every Tuesday UTC. On GitHub it rebuilds the JSON, using the
committed JSON as the seed if the full metadata snapshot is not present, commits
the refreshed JSON back to the repository, then uploads `site/exponentials/` and
deploys it to GitHub Pages. The site/action path serves JSON and renders in the
browser with Plotly; it does not generate matplotlib PNGs. In the repository
settings, set Pages to deploy from GitHub Actions.

Refreshes use separate Monday–Sunday queries and 500-paper pages, rather than
one increasingly large query when several weekly runs have been missed.
Queries include the following Monday's midnight, then exclude that exact
boundary locally, so Sunday's final 59 seconds are not lost.
Transient arXiv API failures (including rate limits and 5xx responses) are
retried with exponential backoff. If a page still fails, the builder reduces its
size (down to 100 papers) and retries the same offset without dropping papers.
Incomplete or inconsistent responses fail the build rather than publishing
partial counts. Counts are replaced only after all requested weeks succeed,
and the final JSON is written atomically. A failed build leaves the previously
deployed site intact. When using the existing JSON seed, `--skip-api-refresh`
only refits existing data; it does not add empty weeks or advance their
freshness date.

Run the regression tests with:

```bash
python -m unittest discover -s tests -v
node tests/test_app_routes.js
```

The build also generates a static directory
for each category, so category selections have shareable Pages URLs such as
`https://jaume.dedios.cat/exponentials/math.CA`.

## Static site

The toggleable site lives in `site/exponentials/` and can be served from a
static host at `/exponentials`, e.g. `jaume.dedios.cat/exponentials`.
Plotly provides the range selector, range slider, drag zoom, scroll zoom, and
modebar controls.

Local preview:

```bash
python3 -m http.server 8000 --directory site
```

Then open `http://localhost:8000/exponentials/`.
