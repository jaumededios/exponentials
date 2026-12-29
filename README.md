# arXiv Math Weekly Exponentials

This workspace downloads arXiv metadata, builds weekly math subcategory counts,
fits sequential two-exponential models, and serves a static Plotly site.

Weekly bins start on Monday, which avoids the daily arXiv announcement hump.
The current partial week is skipped.

The data includes complete weeks from **January 4, 2010** onward. The chart
opens at **May 3, 2021**, preserving the original focus. Use **10Y** for ten
calendar years ending at the latest complete data boundary, or **All** for the
full history; **2021+** restores the default. These buttons are anchored to the
data, not today's date or a previous zoom.

The fitting window uses complete weeks from **May 3, 2021** to before **October 1, 2026**, the start of [arXiv’s updated submission rate limit](https://blog.arxiv.org/2026/10/01/updated-rate-limit-policy/).
The last fitted week is September 21–27. The September 28–October 4 bin
straddles the cutoff and is not fitted. Weekly counts still update and remain
visible outside the window, without extrapolating the fits.
January 1–3, 2010 are present in the separate daily-count export but omitted from
this weekly chart because they are only part of the week beginning December 28.

Counts include primary and cross-listed math categories. Official aliases are
normalized before filtering: `math-ph` to `math.MP`, `cs.IT` to `math.IT`,
`stat.TH` to `math.ST`, and `cs.NA` to `math.NA`. Each paper contributes once
to each matching category and once to All math, so category totals overlap.
The API queries explicitly cover these aliases because a math wildcard alone
can miss alias-only papers. This also prevents Information Theory from being
silently replaced with zeros when the API returns `cs.IT` instead of `math.IT`.

The November 2026 alias repair and 2010 history extension rebuilt counts from validated
metadata snapshots reconciled with current arXiv OAI-PMH records. The source
versions, date range, and aggregate counts are recorded in
`site/exponentials/data/backfill-provenance.json`.

To reproduce the historical import using `weekly_math_counts.csv` from the
validated count package (no full metadata download is required):

```bash
.venv/bin/python scripts/build_exponentials_site.py \
  --counts-csv /path/to/weekly_math_counts.csv --skip-api-refresh
```

The importer checks canonical categories, whole nonnegative counts, category
and union bounds, contiguous Monday dates, and complete non-provisional weeks.
It fails on incomplete requested coverage rather than inventing zeros. The
committed JSON then serves as the seed for ordinary automated refreshes.
`--start-date` is the history-import boundary (default `2010-01-04`);
`--fit-start-date` (default `2021-05-03`) and `--fit-end-date` (exclusive,
default `2026-10-01`) only affect fitting. Existing JSON history
is retained as-is rather than truncated by the import setting.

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

The default updater uses arXiv's official OAI-PMH arXivRaw metadata feed.
It enumerates the relevant record **update** dates through the run date in UTC, then
bins by the UTC **first-version** submission date. It counts primary and
cross-listed categories with the same aliases as the historical import.
It leaves at least one day after the week ends for announcement lag, includes
the run day separately for late announcements, and rechecks recent complete weeks. The migration leaves the previously published
counts untouched: only weeks from the OAI cutover onward are refreshed.
The Atom updater remains available explicitly as `--refresh-feed atom`.

GitHub Actions attempts the refresh on Tuesday (with an evening retry),
Wednesday, and Thursday. Redundant runs skip upstream requests when the
committed data is current, except for one Thursday reconciliation of late
announcements. They retry publishing without rebuilding if the public JSON
differs from the seed.
Each OAI request waits for the preceding one; transient errors are retried
with backoff, respecting Retry-After. The harvester uses bounded date windows.
It discards an inconsistent page walk and retries smaller windows from their
first page, rather than silently skipping duplicates. Persistent errors, invalid
pagination and empty math weeks fail closed, leaving the previous site intact.
A failed week is included the next time a refresh succeeds. New weeks, the
three most recent weeks, and older weeks whose total would change by more than 10% are
independently checked through daily Atom v1-date queries. Normally the two
enumerations must agree on at least 95% of the union of paper IDs. If OAI
lags and is a near-subset (at least half the size, with at least 95% of its IDs
present in Atom), Atom is queried again with separate weekly category searches.
Those two complete search walks must match on at least 99% of their ID union,
and both must corroborate at least 95% of the OAI IDs. Similar aggregate totals
alone are not enough. The validated union recovers late or missing papers
without double-counting, preferring OAI categories for shared IDs. Evidence
counts (including IDs found by only one interface) are recorded in the JSON.
A decrease of more than 10% from published history still fails closed, even
if the interfaces agree, because both can be affected by upstream lag.
All updates are staged until every requested week passes validation.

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
