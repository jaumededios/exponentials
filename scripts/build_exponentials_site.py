#!/usr/bin/env python3
"""Build the static exponentials mini-site data for math arXiv categories."""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import email.utils
import hashlib
import http.client
import json
import math
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Callable

import numpy as np
from scipy.optimize import least_squares


ROOT = Path(__file__).resolve().parents[1]
ATOM_NS = "{http://www.w3.org/2005/Atom}"
OPENSEARCH_NS = "{http://a9.com/-/spec/opensearch/1.1/}"
API_BASE_URL = "https://export.arxiv.org/api/query"
RETRYABLE_HTTP_STATUS_CODES = {429, 500, 502, 503, 504}
MAX_API_RETRY_DELAY_SECONDS = 300.0
MIN_API_BATCH_SIZE = 100
CATEGORY_ALIASES = {
    "math-ph": "math.MP",
    "cs.IT": "math.IT",
    "stat.TH": "math.ST",
    "cs.NA": "math.NA",
}
API_CATEGORY_QUERIES = (
    "cat:math*",
    "(" + " OR ".join(f"cat:{category}" for category in CATEGORY_ALIASES) + ")",
)
DAYS_PER_YEAR = 365.2425
YEAR_ZERO = dt.date(2023, 1, 1)
DEFAULT_HISTORY_START = dt.date(2010, 1, 4)  # First complete Monday–Sunday week.
DEFAULT_FIT_START = dt.date(2021, 5, 3)
DEFAULT_FIT_END = dt.date(2026, 10, 1)  # arXiv submission-rate policy (exclusive).

CATEGORY_LABELS = {
    "all": "All math",
    "math.AG": "Algebraic Geometry",
    "math.AT": "Algebraic Topology",
    "math.AP": "Analysis of PDEs",
    "math.CT": "Category Theory",
    "math.CA": "Classical Analysis and ODEs",
    "math.CO": "Combinatorics",
    "math.AC": "Commutative Algebra",
    "math.CV": "Complex Variables",
    "math.DG": "Differential Geometry",
    "math.DS": "Dynamical Systems",
    "math.FA": "Functional Analysis",
    "math.GM": "General Mathematics",
    "math.GN": "General Topology",
    "math.GR": "Group Theory",
    "math.GT": "Geometric Topology",
    "math.HO": "History and Overview",
    "math.IT": "Information Theory",
    "math.KT": "K-Theory and Homology",
    "math.LO": "Logic",
    "math.MG": "Metric Geometry",
    "math.MP": "Mathematical Physics",
    "math.NA": "Numerical Analysis",
    "math.NT": "Number Theory",
    "math.OA": "Operator Algebras",
    "math.OC": "Optimization and Control",
    "math.PR": "Probability",
    "math.QA": "Quantum Algebra",
    "math.RA": "Rings and Algebras",
    "math.RT": "Representation Theory",
    "math.SG": "Symplectic Geometry",
    "math.SP": "Spectral Theory",
    "math.ST": "Statistics Theory",
    "math-ph": "Mathematical Physics",
}


class IncompleteApiResponse(ValueError):
    """An API response cannot safely replace the published counts."""


def parse_iso_date(value: str) -> dt.date:
    try:
        return dt.date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"expected YYYY-MM-DD, got {value!r}") from exc


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build static data for the exponentials site.")
    parser.add_argument("--source", type=Path, default=ROOT / "data/arxiv-metadata.json")
    parser.add_argument("--counts-csv", type=Path, help="Validated weekly-count CSV used to seed history explicitly")
    parser.add_argument(
        "--output",
        type=Path,
        default=ROOT / "site/exponentials/data/series.json",
    )
    parser.add_argument("--start-date", type=parse_iso_date, default=DEFAULT_HISTORY_START)
    parser.add_argument("--fit-start-date", type=parse_iso_date, default=DEFAULT_FIT_START)
    parser.add_argument("--fit-end-date", type=parse_iso_date, default=DEFAULT_FIT_END,
                        help="Exclusive fitting cutoff; only full weeks before it are used")
    parser.add_argument("--today", type=parse_iso_date, default=dt.datetime.now(dt.UTC).date())
    parser.add_argument("--refresh-lookback-weeks", type=int, default=3)
    parser.add_argument("--api-sleep-seconds", type=float, default=3.1)
    parser.add_argument("--api-max-retries", type=int, default=5)
    parser.add_argument("--api-retry-backoff-seconds", type=float, default=15.0)
    parser.add_argument("--random-starts", type=int, default=500)
    parser.add_argument("--max-nfev", type=int, default=500)
    parser.add_argument("--seed", type=int, default=20260628)
    parser.add_argument("--max-slow-rate-per-year", type=float, default=1.0)
    parser.add_argument("--max-fast-rate-per-year", type=float, default=12.0)
    parser.add_argument("--refresh-feed", choices=("oai", "atom"), default="oai")
    parser.add_argument("--skip-api-refresh", action="store_true")
    return parser.parse_args()


def monday_start(day: dt.date) -> dt.date:
    return day - dt.timedelta(days=day.weekday())


def latest_complete_week(today: dt.date) -> dt.date:
    return monday_start(today) - dt.timedelta(days=7)


def week_range(start: dt.date, end: dt.date) -> list[dt.date]:
    weeks = []
    current = start
    while current <= end:
        weeks.append(current)
        current += dt.timedelta(days=7)
    return weeks


def math_categories(categories: str) -> list[str]:
    return sorted(
        {
            canonical_category(category)
            for category in categories.split()
            if canonical_category(category).startswith("math.")
        }
    )


def canonical_category(category: str) -> str:
    return CATEGORY_ALIASES.get(category, category)


def parse_v1_date(record: dict[str, Any]) -> dt.date | None:
    versions = record.get("versions") or []
    if versions:
        created = versions[0].get("created")
        if created:
            try:
                parsed = email.utils.parsedate_to_datetime(created)
            except (TypeError, ValueError):
                parsed = None
            if parsed is not None:
                return parsed.date()
    update_date = record.get("update_date")
    if update_date:
        try:
            return dt.date.fromisoformat(update_date)
        except ValueError:
            return None
    return None


def empty_counts(weeks: list[dt.date]) -> list[int]:
    return [0 for _ in weeks]


def iter_records(source: Path, progress_every: int = 500_000):
    with source.open("r", encoding="utf-8") as handle:
        for line_no, line in enumerate(handle, start=1):
            if progress_every and line_no % progress_every == 0:
                print(f"read {line_no:,} snapshot records")
            if not line.strip():
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"invalid JSON on line {line_no}") from exc


def load_from_source(source: Path, start_date: dt.date, last_week: dt.date) -> tuple[list[dt.date], dict[str, list[int]]]:
    weeks = week_range(start_date, last_week)
    week_index = {week: index for index, week in enumerate(weeks)}
    counts: dict[str, list[int]] = {"all": empty_counts(weeks)}
    last_date = last_week + dt.timedelta(days=6)

    for record in iter_records(source):
        categories = math_categories(record.get("categories") or "")
        if not categories:
            continue
        v1_date = parse_v1_date(record)
        if v1_date is None or v1_date < start_date or v1_date > last_date:
            continue
        week = monday_start(v1_date)
        index = week_index.get(week)
        if index is None:
            continue
        counts["all"][index] += 1
        for category in categories:
            counts.setdefault(category, empty_counts(weeks))[index] += 1
    return weeks, counts


def load_existing(path: Path) -> tuple[list[dt.date], dict[str, list[int]]] | None:
    if not path.exists():
        return None
    payload = json.loads(path.read_text(encoding="utf-8"))
    weeks = [dt.date.fromisoformat(week) for week in payload["weeks"]]
    counts = {
        series_id: [int(value) for value in series["counts"]]
        for series_id, series in payload["series"].items()
    }
    return weeks, counts


def load_counts_csv(
    path: Path, start_date: dt.date, last_week: dt.date,
) -> tuple[list[dt.date], dict[str, list[int]]]:
    """Import complete observed weeks, never turn missing/provisional data into zeros."""
    series_ids = sorted(key for key in CATEGORY_LABELS if key == "all" or key.startswith("math."))
    columns = {"week_start_utc", "days_in_scope", "full_calendar_week", "provisional", *series_ids}
    weeks: list[dt.date] = []
    counts = {key: [] for key in series_ids}
    previous = None
    with path.open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames is None or set(reader.fieldnames) != columns or len(reader.fieldnames) != len(columns):
            raise ValueError("weekly CSV must have exactly the canonical count and coverage columns")
        for row in reader:
            week = dt.date.fromisoformat(row["week_start_utc"])
            if week.weekday() != 0 or (previous is not None and week != previous + dt.timedelta(days=7)):
                raise ValueError("weekly CSV dates must be unique, contiguous Mondays")
            previous = week
            if None in row or any(value is None for value in row.values()):
                raise ValueError("weekly CSV has a malformed row")
            if row["full_calendar_week"] not in {"true", "false"} or row["provisional"] not in {"true", "false"}:
                raise ValueError("weekly CSV has invalid coverage flags")
            if row["days_in_scope"] not in {str(day) for day in range(1, 8)}:
                raise ValueError("weekly CSV has invalid days_in_scope")
            if (row["days_in_scope"] == "7") != (row["full_calendar_week"] == "true"):
                raise ValueError("weekly CSV has inconsistent coverage flags")
            values = {}
            for key in series_ids:
                if re.fullmatch(r"[0-9]+", row[key]) is None:
                    raise ValueError(f"weekly CSV has invalid {key} count")
                values[key] = int(row[key])
            category_values = [value for key, value in values.items() if key != "all"]
            if max(category_values) > values["all"] or values["all"] > sum(category_values):
                raise ValueError("weekly CSV violates category/union count bounds")
            if week < start_date or week > last_week:
                continue
            if row["full_calendar_week"] != "true" or row["provisional"] != "false":
                raise ValueError("requested weekly CSV range includes partial or provisional data")
            weeks.append(week)
            for key in series_ids:
                counts[key].append(values[key])
    if not weeks or weeks[0] != start_date:
        raise ValueError("weekly CSV does not cover the requested history start")
    return weeks, counts


def retry_after_seconds(error: Exception) -> float | None:
    if not isinstance(error, urllib.error.HTTPError) or error.headers is None:
        return None
    value = error.headers.get("Retry-After")
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        try:
            retry_at = email.utils.parsedate_to_datetime(value)
        except (TypeError, ValueError):
            return None
        if retry_at.tzinfo is None:
            retry_at = retry_at.replace(tzinfo=dt.UTC)
        return max(0.0, (retry_at - dt.datetime.now(dt.UTC)).total_seconds())


def is_retryable_api_error(error: Exception) -> bool:
    if isinstance(error, urllib.error.HTTPError):
        return error.code in RETRYABLE_HTTP_STATUS_CODES
    return isinstance(error, (urllib.error.URLError, TimeoutError, http.client.IncompleteRead, ET.ParseError, IncompleteApiResponse))


def fetch_xml_root(
    request: urllib.request.Request,
    max_retries: int,
    retry_backoff_seconds: float,
    validate: Callable[[ET.Element], None] | None = None,
) -> ET.Element:
    for attempt in range(max_retries + 1):
        try:
            with urllib.request.urlopen(request, timeout=90) as response:
                root = ET.fromstring(response.read())
            if validate is not None:
                validate(root)
            return root
        except (urllib.error.URLError, TimeoutError, http.client.IncompleteRead, ET.ParseError, IncompleteApiResponse) as error:
            if not is_retryable_api_error(error) or attempt >= max_retries:
                raise
            exponential_delay = retry_backoff_seconds * (2**attempt)
            server_delay = retry_after_seconds(error) or 0.0
            delay = max(
                min(MAX_API_RETRY_DELAY_SECONDS, exponential_delay),
                server_delay,
            )
            print(
                f"arXiv API request failed ({error}); "
                f"retrying in {delay:g}s ({attempt + 1}/{max_retries})",
                file=sys.stderr,
            )
            time.sleep(delay)
    raise RuntimeError("unreachable arXiv API retry state")


# Kept for callers and tests using the legacy Atom helper.
fetch_atom_root = fetch_xml_root


def fetch_query(
    query: str,
    api_sleep_seconds: float,
    batch_size: int = 500,
    max_retries: int = 5,
    retry_backoff_seconds: float = 15.0,
) -> list[ET.Element]:
    if batch_size < 1:
        raise ValueError("batch_size must be positive")
    entries: list[ET.Element] = []
    seen_ids: set[str] = set()
    total: int | None = None
    start = 0

    def validate_page(root: ET.Element) -> None:
        if root.tag != ATOM_NS + "feed":
            raise IncompleteApiResponse("arXiv returned a non-Atom response")
        raw_total = root.findtext(OPENSEARCH_NS + "totalResults")
        try:
            page_total = int(raw_total) if raw_total is not None else -1
        except ValueError as exc:
            raise IncompleteApiResponse("invalid arXiv totalResults") from exc
        if page_total < 0:
            raise IncompleteApiResponse("missing or negative arXiv totalResults")
        if total is not None and page_total != total:
            raise IncompleteApiResponse("arXiv result count changed during pagination")
        page_start = root.findtext(OPENSEARCH_NS + "startIndex")
        if page_start != str(start):
            raise IncompleteApiResponse("arXiv returned the wrong page")
        page_entries = root.findall(ATOM_NS + "entry")
        if len(page_entries) > batch_size or start + len(page_entries) > page_total:
            raise IncompleteApiResponse("arXiv page exceeds its result count")
        if not page_entries and start < page_total:
            raise IncompleteApiResponse("arXiv returned an empty page before the end")
        page_ids: set[str] = set()
        for entry in page_entries:
            identifier = entry_id(entry)
            if not identifier or identifier in seen_ids or identifier in page_ids:
                raise IncompleteApiResponse("arXiv returned missing or duplicate paper IDs")
            try:
                week = entry_week(entry)
            except ValueError as exc:
                raise IncompleteApiResponse("arXiv returned an invalid publication date") from exc
            if week is None or not entry_categories(entry):
                raise IncompleteApiResponse("arXiv returned an error or incomplete math entry")
            page_ids.add(identifier)

    while total is None or start < total:
        params = {
            "search_query": query,
            "start": str(start),
            "max_results": str(batch_size),
            "sortBy": "submittedDate",
            "sortOrder": "ascending",
        }
        url = API_BASE_URL + "?" + urllib.parse.urlencode(params)
        request = urllib.request.Request(
            url,
            headers={"User-Agent": "arxiv-exponentials-site-refresh/1.0"},
        )
        print(f"arXiv: {query}, offset {start}, page size {batch_size}", flush=True)
        try:
            root = fetch_atom_root(request, max_retries, retry_backoff_seconds, validate_page)
        except (urllib.error.URLError, TimeoutError, http.client.IncompleteRead, ET.ParseError, IncompleteApiResponse) as error:
            # Large responses can repeatedly fail upstream. Retain completed pages
            # and retry only this offset with a smaller request, never silently skip it.
            if not is_retryable_api_error(error) or batch_size <= MIN_API_BATCH_SIZE:
                raise
            batch_size = max(MIN_API_BATCH_SIZE, batch_size // 2)
            print(f"reducing arXiv page size to {batch_size}", file=sys.stderr)
            time.sleep(max(api_sleep_seconds, retry_after_seconds(error) or 0.0))
            continue
        if total is None:
            total = int(root.findtext(OPENSEARCH_NS + "totalResults"))
        page_entries = root.findall(ATOM_NS + "entry")
        entries.extend(page_entries)
        seen_ids.update(entry_id(entry) for entry in page_entries)
        start += len(page_entries)
        if start < total:
            time.sleep(api_sleep_seconds)
    return entries


def entry_id(entry: ET.Element) -> str:
    identifier = (entry.findtext(ATOM_NS + "id") or "").strip()
    # Preserve legacy IDs such as math/0501234 and deduplicate paper versions.
    identifier = identifier.split("/abs/", 1)[-1]
    return re.sub(r"v\d+$", "", identifier)


def entry_categories(entry: ET.Element) -> list[str]:
    return math_categories(" ".join(
        node.attrib.get("term", "")
        for node in entry.findall(ATOM_NS + "category")
    ))


def entry_published(entry: ET.Element) -> dt.datetime | None:
    published = entry.findtext(ATOM_NS + "published")
    if not published:
        return None
    timestamp = dt.datetime.fromisoformat(published)
    if timestamp.tzinfo is None:
        raise ValueError("arXiv publication timestamp has no timezone")
    return timestamp.astimezone(dt.UTC)


def entry_week(entry: ET.Element) -> dt.date | None:
    published = entry_published(entry)
    return monday_start(published.date()) if published is not None else None


def extend_weeks(weeks: list[dt.date], counts: dict[str, list[int]], last_week: dt.date) -> None:
    if not weeks:
        return
    current = weeks[-1] + dt.timedelta(days=7)
    while current <= last_week:
        weeks.append(current)
        for values in counts.values():
            values.append(0)
        current += dt.timedelta(days=7)


def refresh_from_api(
    weeks: list[dt.date],
    counts: dict[str, list[int]],
    first_week: dt.date,
    last_week: dt.date,
    api_sleep_seconds: float,
    api_max_retries: int,
    api_retry_backoff_seconds: float,
) -> dict[str, Any]:
    if first_week > last_week:
        return {"refreshed_weeks": [], "api_unique_entries_fetched": 0}
    week_index = {week: index for index, week in enumerate(weeks)}
    refresh_weeks = week_range(first_week, last_week)
    if any(week not in week_index for week in refresh_weeks):
        raise ValueError("refresh range is outside the output weeks")
    # Stage the entire refresh. A failure must not zero or partially replace a seed.
    refreshed_counts: dict[str, list[int]] = {"all": empty_counts(weeks)}
    queries: list[str] = []
    unique_entries = 0
    for week in refresh_weeks:
        start_stamp = week.strftime("%Y%m%d") + "0000"
        next_week = week + dt.timedelta(days=7)
        # arXiv interprets 2359 as 23:59:00, not the whole final minute.
        # Query through the next midnight and apply a half-open interval locally.
        range_end = dt.datetime.combine(next_week, dt.time(), tzinfo=dt.UTC)
        end_stamp = next_week.strftime("%Y%m%d") + "0000"
        date_filter = f"submittedDate:[{start_stamp} TO {end_stamp}]"
        entries_by_id: dict[str, ET.Element] = {}
        # Keep requests bounded even when recovering months of missed refreshes.
        # The search API omits redundant aliases from Atom categories and a
        # math wildcard does not include every alias-only paper (notably cs.IT).
        for category_query in API_CATEGORY_QUERIES:
            query = f"{category_query} AND {date_filter}"
            queries.append(query)
            for entry in fetch_query(
                query,
                api_sleep_seconds,
                max_retries=api_max_retries,
                retry_backoff_seconds=api_retry_backoff_seconds,
            ):
                published = entry_published(entry)
                if published == range_end:
                    continue  # Inclusive API upper bound belongs to the next week.
                if published is None or monday_start(published.date()) != week:
                    raise IncompleteApiResponse("arXiv returned a paper outside the requested week")
                identifier = entry_id(entry)
                if identifier in entries_by_id:
                    # Cross-list queries can see different versions of one paper.
                    previous = entries_by_id[identifier]
                    for category in entry_categories(entry):
                        if category not in entry_categories(previous):
                            ET.SubElement(previous, ATOM_NS + "category", {"term": category})
                else:
                    entries_by_id[identifier] = entry
            time.sleep(api_sleep_seconds)

        for entry in entries_by_id.values():
            if entry_week(entry) != week:
                raise IncompleteApiResponse("arXiv returned a paper outside the requested week")
            index = week_index[week]
            refreshed_counts["all"][index] += 1
            for category in entry_categories(entry):
                refreshed_counts.setdefault(category, empty_counts(weeks))[index] += 1
        unique_entries += len(entries_by_id)
        print(f"fetched week {week}: {len(entries_by_id):,} unique papers", flush=True)

    for category in counts.keys() | refreshed_counts.keys():
        values = counts.setdefault(category, empty_counts(weeks))
        replacement = refreshed_counts.get(category, empty_counts(weeks))
        for week in refresh_weeks:
            index = week_index[week]
            values[index] = replacement[index]
    return {
        "refreshed_weeks": [week.isoformat() for week in refresh_weeks],
        "api_unique_entries_fetched": unique_entries,
        "api_queries": queries,
    }


# Require high *ID* agreement, not merely similar counts. Both endpoints
# use arXiv metadata, but have different pagination and indexing paths.
MAX_RECONCILIATION_DIFFERENCE = 0.05
PUBLISHED_COUNT_GUARD = 0.10


def audit_atom_week(week, delay, retries, backoff):
    """Independently enumerate UTC v1 IDs in small, half-open daily windows."""
    papers = {}
    category_query = "(cat:math* OR " + " OR ".join(
        f"cat:{category}" for category in CATEGORY_ALIASES
    ) + ")"
    for day_offset in range(7):
        day = week + dt.timedelta(days=day_offset)
        next_day = day + dt.timedelta(days=1)
        query = (f"{category_query} AND submittedDate:"
                 f"[{day:%Y%m%d}0000 TO {next_day:%Y%m%d}0000]")
        # Same official category union, independently paginated by v1 date.
        time.sleep(max(3.1, delay))
        entries = fetch_query(query, max(3.1, delay), batch_size=1000,
                              max_retries=retries, retry_backoff_seconds=backoff)
        for entry in entries:
            published = entry_published(entry)
            if published == dt.datetime.combine(next_day, dt.time(), tzinfo=dt.UTC):
                continue  # inclusive upper bound
            identifier = entry_id(entry)
            categories = entry_categories(entry)
            if (published is None or published.date() != day
                    or not identifier or not categories or identifier in papers):
                raise IncompleteApiResponse(f"Invalid Atom audit record for {day}: {identifier}")
            papers[identifier] = categories
    return papers


def audit_atom_week_partitioned(week, delay, retries, backoff):
    """Second Atom walk using weekly windows and separate category searches.

    This exercises different filters/pagination on the same search index, not
    a third independent data source. It is only needed when OAI is clearly late.
    """
    papers = {}
    next_week = week + dt.timedelta(days=7)
    end = dt.datetime.combine(next_week, dt.time(), tzinfo=dt.UTC)
    date_filter = f"submittedDate:[{week:%Y%m%d}0000 TO {next_week:%Y%m%d}0000]"
    for category_query in API_CATEGORY_QUERIES:
        time.sleep(max(3.1, delay))
        entries = fetch_query(f"{category_query} AND {date_filter}", max(3.1, delay),
                              batch_size=1000, max_retries=retries,
                              retry_backoff_seconds=backoff)
        for entry in entries:
            published = entry_published(entry)
            if published == end:
                continue
            identifier = entry_id(entry)
            categories = entry_categories(entry)
            if (published is None or monday_start(published.date()) != week
                    or not identifier or not categories):
                raise IncompleteApiResponse(f"Invalid partitioned Atom record for {week}: {identifier}")
            # One cross-listed paper can appear in both category queries.
            papers[identifier] = sorted(set(papers.get(identifier, ())) | set(categories))
    return papers


def reconcile_week(week, oai, atom, verify_atom=None):
    """Combine validated IDs, with a stricter fallback for delayed bulk metadata.

    Usually the two interfaces must agree on at least 95% of the union.
    If OAI is a substantial near-subset of Atom, independently walk the Atom
    index again with different query boundaries to validate the larger set.
    No fallback for unrelated sets or insufficient OAI corroboration.
    """
    common = oai.keys() & atom.keys()
    union = oai.keys() | atom.keys()
    evidence = {
        "oai": len(oai), "atom": len(atom), "shared": len(common),
        "oai_only": len(oai.keys() - atom.keys()),
        "atom_only": len(atom.keys() - oai.keys()),
    }
    if not common or len(union - common) > MAX_RECONCILIATION_DIFFERENCE * len(union):
        # The Christmas holiday release, for example, was visible in the
        # search index before OAI exposed the corresponding update records.
        substantial_subset = (
            len(atom) > len(oai)
            and len(oai) >= 0.5 * len(atom)
            and len(common) >= (1 - MAX_RECONCILIATION_DIFFERENCE) * len(oai)
        )
        if not substantial_subset or verify_atom is None:
            raise IncompleteApiResponse(
                f"Independent ID audit disagrees for {week}: "
                f"OAI={len(oai)}, Atom={len(atom)}, shared={len(common)}"
            )
        second = verify_atom()
        atom_common = atom.keys() & second.keys()
        atom_union = atom.keys() | second.keys()
        # Two different complete query walks must agree on at least 99% of
        # their ID union, and both must contain nearly all OAI IDs.
        if (len(atom_union - atom_common) > 0.01 * len(atom_union)
                or len(oai.keys() & second.keys()) < (1 - MAX_RECONCILIATION_DIFFERENCE) * len(oai)):
            raise IncompleteApiResponse(
                f"Partitioned Atom fallback disagrees for {week}: "
                f"daily={len(atom)}, partitioned={len(second)}, shared={len(atom_common)}"
            )
        evidence.update({"mode": "validated_atom_fallback", "atom_partitioned": len(second),
                         "atom_partitioned_shared": len(atom_common)})
        # Prefer the combined search category results for Atom-only IDs.
        atom = {id: sorted(set(atom.get(id, ())) | set(second.get(id, ()))) for id in atom_union}
    else:
        evidence["mode"] = "oai_atom_agreement"
    # OAI arXivRaw keeps canonical alias information for shared IDs.
    combined = {**atom, **oai}
    evidence["reconciled"] = len(combined)
    print(f"Reconciled {week}: {evidence}", flush=True)
    return combined, evidence


def refresh_from_oai(weeks, counts, first, last, today, delay, retries, backoff):
    # Keep the module beside this script; tests also import this file by path.
    module_dir = str(Path(__file__).resolve().parent)
    if module_dir not in sys.path:
        sys.path.insert(0, module_dir)
    from oai_refresh import harvest

    if first > last:
        return {"refreshed_weeks": []}
    if (today - last).days < 8:
        raise ValueError("Wait at least one day after week end for arXiv announcement and metadata lag")
    refresh_weeks = week_range(first, last)
    wk_index = {week: index for index, week in enumerate(weeks)}
    if any(week not in wk_index for week in refresh_weeks):
        raise ValueError("OAI refresh range is outside the output weeks")
    staged = {week: {} for week in refresh_weeks}
    # Sunday v1 submissions can first appear in a Monday-night US announcement,
    # which is Tuesday in UTC. Harvest through today, but bin only complete weeks.
    until = today

    def fetch(request):
        return fetch_xml_root(request, retries, backoff)

    # Use update dates for selection, but UTC v1 dates for binning.
    for record in harvest(first, until, fetch, lambda: time.sleep(max(3.1, delay))):
        if record.published is None:
            continue
        bucket = staged.get(monday_start(record.published))
        categories = math_categories(record.categories)
        if bucket is None or not categories:
            continue
        if record.identifier in bucket:
            raise IncompleteApiResponse(f"Duplicate math ID: {record.identifier}")
        bucket[record.identifier] = categories

    audits = {}
    aggregate = {}
    reconciled_ids = set()
    for week, papers in staged.items():
        old = counts["all"][wk_index[week]]
        # Audit the three recent weeks every time, including on Thursday, so
        # previously recovered Atom-only papers are not silently lost on the
        # next refresh. Also audit unfilled and materially changed older weeks.
        recent = week >= last - dt.timedelta(days=14)
        if not old or recent or abs(len(papers) - old) > PUBLISHED_COUNT_GUARD * old:
            atom = audit_atom_week(week, delay, retries, backoff)
            papers, evidence = reconcile_week(
                week, papers, atom,
                lambda: audit_atom_week_partitioned(week, delay, retries, backoff),
            )
            audits[week.isoformat()] = {"previous": old, **evidence}
        if not papers:
            raise IncompleteApiResponse(f"No math papers for OAI week {week}; retaining published JSON")
        # A large fall in the published history may mean both indexes share an
        # upstream outage. Do not silently erase previously counted papers.
        if old and len(papers) < (1 - PUBLISHED_COUNT_GUARD) * old:
            raise IncompleteApiResponse(
                f"Unexpected decrease in math count for {week}: {old} to {len(papers)}"
            )
        # A conflicting v1 week between feeds must not count one paper twice.
        if reconciled_ids.intersection(papers):
            raise IncompleteApiResponse(f"Reconciled paper ID occurs in multiple weeks: {week}")
        reconciled_ids.update(papers)
        bucket = {"all": len(papers)}
        for categories in papers.values():
            for cat in categories:
                bucket[cat] = bucket.get(cat, 0) + 1
        aggregate[week] = bucket
        print(f"Math week {week}: {bucket['all']:,} unique papers", flush=True)

    # Nothing is applied before all pages, independent audits and weeks pass.
    categories = counts.keys() | {category for bucket in aggregate.values() for category in bucket}
    for category in categories:
        values = counts.setdefault(category, empty_counts(weeks))
        for week, bucket in aggregate.items():
            values[wk_index[week]] = bucket.get(category, 0)
    return {
        "refreshed_weeks": [week.isoformat() for week in refresh_weeks],
        "api_unique_entries_fetched": sum(bucket["all"] for bucket in aggregate.values()),
        "feed": "OAI-PMH arXivRaw",
        "oai_datestamps_through": until.isoformat(),
        "independent_id_audits": audits,
    }


def normalized_time(weeks: list[dt.date]) -> tuple[np.ndarray, np.ndarray, float, float]:
    years_since_2023 = np.array(
        [(week - YEAR_ZERO).days / DAYS_PER_YEAR for week in weeks],
        dtype=float,
    )
    mean = float(years_since_2023.mean())
    scale = float(years_since_2023.std(ddof=0))
    if scale <= 0:
        raise ValueError("time normalization scale is zero")
    return years_since_2023, (years_since_2023 - mean) / scale, mean, scale


def single_predict_normalized(params: np.ndarray, z: np.ndarray) -> np.ndarray:
    log_amp, rate = params
    return np.exp(np.clip(log_amp + rate * z, -50, 50))


def weighted_residuals(
    params: np.ndarray,
    z: np.ndarray,
    target: np.ndarray,
    weight_reference: np.ndarray,
) -> np.ndarray:
    return (single_predict_normalized(params, z) - target) / np.sqrt(
        np.maximum(weight_reference, 1.0)
    )


def deterministic_single_guesses(
    y: np.ndarray,
    z: np.ndarray,
    min_rate_z: float,
    max_rate_z: float,
) -> list[np.ndarray]:
    log_y = np.log(np.maximum(y, 1.0))
    slope, intercept = np.polyfit(z, log_y, deg=1)
    slope = float(np.clip(slope, min_rate_z, max_rate_z))
    median = float(np.median(y))
    return [
        np.array([intercept, slope]),
        np.array([math.log(max(median, 1.0)), min_rate_z]),
        np.array([math.log(max(median, 1.0)), slope]),
        np.array([math.log(max(median, 1.0)), max_rate_z]),
    ]


def deterministic_residual_guesses(
    residual: np.ndarray,
    z: np.ndarray,
    min_rate_z: float,
    max_rate_z: float,
) -> list[np.ndarray]:
    positive = np.maximum(residual, 0.0)
    positive_nonzero = positive[positive > 1.0]
    typical = float(np.percentile(positive_nonzero, 75)) if len(positive_nonzero) else 1.0
    usable = residual > max(1.0, float(np.std(residual)) * 0.25)
    if int(np.sum(usable)) >= 3:
        slope, intercept = np.polyfit(
            z[usable],
            np.log(np.maximum(residual[usable], 1.0)),
            deg=1,
        )
        slope = float(np.clip(slope, min_rate_z, max_rate_z))
    else:
        slope = float(np.clip(min_rate_z + 0.5 * (max_rate_z - min_rate_z), min_rate_z, max_rate_z))
        intercept = math.log(max(typical, 1.0))
    return [
        np.array([float(intercept), slope]),
        np.array([math.log(max(typical, 1e-6)), min_rate_z]),
        np.array([math.log(max(typical, 1e-6)), 0.5 * (min_rate_z + max_rate_z)]),
        np.array([math.log(1e-3), max_rate_z]),
        np.array([math.log(1e-6), max_rate_z]),
    ]


def smart_center(
    target: np.ndarray,
    z: np.ndarray,
    min_rate_z: float,
    max_rate_z: float,
    residual_stage: bool,
) -> tuple[float, float, float]:
    if residual_stage:
        usable = target > max(1.0, float(np.std(target)) * 0.25)
        if int(np.sum(usable)) >= 3:
            slope, intercept = np.polyfit(
                z[usable],
                np.log(np.maximum(target[usable], 1.0)),
                deg=1,
            )
            typical = float(np.percentile(np.maximum(target[usable], 1.0), 75))
        else:
            positive = np.maximum(target, 0.0)
            nonzero = positive[positive > 1.0]
            typical = float(np.percentile(nonzero, 75)) if len(nonzero) else 1.0
            intercept = math.log(max(typical, 1.0))
            slope = min_rate_z + 0.6 * (max_rate_z - min_rate_z)
    else:
        slope, intercept = np.polyfit(z, np.log(np.maximum(target, 1.0)), deg=1)
        typical = float(np.median(np.maximum(target, 1.0)))
    return (
        float(intercept),
        float(np.clip(slope, min_rate_z, max_rate_z)),
        max(float(typical), 1.0),
    )


def random_smart_guess(
    rng: np.random.Generator,
    target: np.ndarray,
    z: np.ndarray,
    min_rate_z: float,
    max_rate_z: float,
    residual_stage: bool,
) -> np.ndarray:
    center_log_amp, center_rate, typical = smart_center(
        target,
        z,
        min_rate_z,
        max_rate_z,
        residual_stage,
    )
    rate_span = max_rate_z - min_rate_z
    if residual_stage and rng.random() < 0.35:
        rate = rng.uniform(min_rate_z + 0.35 * rate_span, max_rate_z)
        log_amp = rng.normal(math.log(max(typical, 1.0)), 1.6)
    else:
        rate = rng.normal(center_rate, max(0.05, 0.12 * rate_span))
        log_amp = rng.normal(center_log_amp, 0.4 if not residual_stage else 0.9)
    return np.array(
        [
            float(np.clip(log_amp, math.log(1e-12), math.log(1e5))),
            float(np.clip(rate, min_rate_z, max_rate_z)),
        ]
    )


def fit_single_many_starts(
    target: np.ndarray,
    weight_reference: np.ndarray,
    z: np.ndarray,
    random_starts: int,
    max_nfev: int,
    seed: int,
    min_rate_z: float,
    max_rate_z: float,
    residual_stage: bool,
) -> Any:
    lower = np.array([math.log(1e-12), min_rate_z])
    upper = np.array([math.log(1e5), max_rate_z])
    rng = np.random.default_rng(seed)
    if residual_stage:
        guesses = deterministic_residual_guesses(target, z, min_rate_z, max_rate_z)
    else:
        guesses = deterministic_single_guesses(target, z, min_rate_z, max_rate_z)
    guesses.extend(
        random_smart_guess(rng, target, z, min_rate_z, max_rate_z, residual_stage)
        for _ in range(random_starts)
    )

    best = None
    for guess in guesses:
        result = least_squares(
            weighted_residuals,
            np.clip(guess, lower, upper),
            args=(z, target, weight_reference),
            bounds=(lower, upper),
            loss="soft_l1",
            f_scale=1.0,
            x_scale="jac",
            max_nfev=max_nfev,
        )
        if best is None or result.cost < best.cost:
            best = result
    if best is None:
        raise RuntimeError("no fit attempts completed")
    return best


def component_from_single_params(
    params: np.ndarray,
    time_mean: float,
    time_scale: float,
    component: int,
    stage: str,
) -> dict[str, Any]:
    log_amp_z0, rate_z = params
    rate_per_year = float(rate_z / time_scale)
    coefficient_at_2023 = float(math.exp(log_amp_z0 - rate_z * time_mean / time_scale))
    doubling_time_years = float(math.log(2) / rate_per_year) if rate_per_year > 0 else None
    return {
        "component": component,
        "stage": stage,
        "coefficient_at_2023": coefficient_at_2023,
        "rate_per_year": rate_per_year,
        "doubling_time_years": doubling_time_years,
        "half_life_years": None,
    }


def year_model_prediction(components: list[dict[str, Any]], years_since_2023: np.ndarray) -> np.ndarray:
    total = np.zeros_like(years_since_2023, dtype=float)
    for component in components:
        total += component["coefficient_at_2023"] * np.exp(
            component["rate_per_year"] * years_since_2023
        )
    return total


def stable_seed(base_seed: int, series_id: str) -> int:
    digest = hashlib.sha256(series_id.encode("utf-8")).hexdigest()
    return base_seed + int(digest[:8], 16) % 1_000_000


def fit_counts(
    series_id: str,
    weeks: list[dt.date],
    values: list[int],
    seed: int,
    random_starts: int,
    max_nfev: int,
    max_slow_rate_per_year: float,
    max_fast_rate_per_year: float,
) -> dict[str, Any]:
    y = np.array(values, dtype=float)
    years_since_2023, z, time_mean, time_scale = normalized_time(weeks)
    slow_best = fit_single_many_starts(
        y,
        y,
        z,
        random_starts,
        max_nfev,
        stable_seed(seed, series_id),
        0.0,
        max_slow_rate_per_year * time_scale,
        residual_stage=False,
    )
    slow_component = component_from_single_params(
        slow_best.x,
        time_mean,
        time_scale,
        component=1,
        stage="slow_first_stage",
    )
    slow_fit = year_model_prediction([slow_component], years_since_2023)
    residual_target = y - slow_fit
    fast_best = fit_single_many_starts(
        residual_target,
        y,
        z,
        random_starts,
        max_nfev,
        stable_seed(seed + 1, series_id),
        0.0,
        max_fast_rate_per_year * time_scale,
        residual_stage=True,
    )
    fast_component = component_from_single_params(
        fast_best.x,
        time_mean,
        time_scale,
        component=2,
        stage="fast_residual_stage",
    )
    fast_fit = year_model_prediction([fast_component], years_since_2023)
    total_fit = slow_fit + fast_fit
    residual = y - total_fit
    rss = float(np.sum(np.square(residual)))
    tss = float(np.sum(np.square(y - y.mean())))
    return {
        "slow": [round(float(value), 4) for value in slow_fit],
        "fast": [round(float(value), 4) for value in fast_fit],
        "total_fit": [round(float(value), 4) for value in total_fit],
        "components": [slow_component, fast_component],
        "fit_quality": {
            "rmse": float(math.sqrt(rss / len(y))),
            "r_squared": float(1.0 - rss / tss) if tss > 0 else None,
        },
    }


def label_for(series_id: str) -> str:
    if series_id in CATEGORY_LABELS:
        return CATEGORY_LABELS[series_id]
    if series_id.startswith("math."):
        return series_id.removeprefix("math.")
    return series_id


def display_order(series_id: str, counts: list[int]) -> tuple[int, str]:
    if series_id == "all":
        return (-10**12, "All math")
    return (-sum(counts), label_for(series_id))


def write_site_data(
    path: Path,
    weeks: list[dt.date],
    counts: dict[str, list[int]],
    args: argparse.Namespace,
    api_stats: dict[str, Any],
) -> None:
    fit_offset = next((index for index, week in enumerate(weeks) if week >= args.fit_start_date), len(weeks))
    # The Monday–Sunday bin must end before the cutoff, not just start before it.
    fit_stop = next(
        (index for index, week in enumerate(weeks) if week + dt.timedelta(days=7) > args.fit_end_date),
        len(weeks),
    )
    if fit_stop - fit_offset < 2:
        raise ValueError("at least two complete weeks are required in the fitting window")
    output: dict[str, Any] = {
        "generated_at_utc": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
        "start_date": weeks[0].isoformat(),
        "fit_start_date": weeks[fit_offset].isoformat(),
        "fit_end_date_exclusive": args.fit_end_date.isoformat(),
        "fit_last_week": weeks[fit_stop - 1].isoformat(),
        "default_view_start_date": weeks[fit_offset].isoformat(),
        "latest_complete_week": weeks[-1].isoformat(),
        "week_start_convention": "Monday",
        "model": "Sequential robust weighted fit: slow exponential first, then an exponential fit to the residual.",
        "random_starts_per_stage": args.random_starts,
        "random_region": "smart",
        "weeks": [week.isoformat() for week in weeks],
        "api_refresh": api_stats,
        "series": {},
    }
    ordered_ids = sorted(counts, key=lambda key: display_order(key, counts[key]))
    for series_id in ordered_ids:
        values = counts[series_id]
        if series_id != "all" and sum(values) <= 0:
            continue
        print(f"fit {series_id}: {sum(values):,} papers")
        fit = fit_counts(
            series_id,
            weeks[fit_offset:fit_stop],
            values[fit_offset:fit_stop],
            args.seed,
            args.random_starts,
            args.max_nfev,
            args.max_slow_rate_per_year,
            args.max_fast_rate_per_year,
        )
        # Keep the full observed series without extrapolating the fit.
        for key in ("slow", "fast", "total_fit"):
            fit[key] = [None] * fit_offset + fit[key] + [None] * (len(weeks) - fit_stop)
        output["series"][series_id] = {
            "id": series_id,
            "label": label_for(series_id),
            "counts": values,
            **fit,
        }

    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = path.with_suffix(path.suffix + ".tmp")
    temporary_path.write_text(json.dumps(output, separators=(",", ":"), sort_keys=True) + "\n", encoding="utf-8")
    temporary_path.replace(path)
    print(f"wrote {path}")


def write_category_routes(site_dir: Path, series_ids: list[str]) -> None:
    """Create real Pages directories for category deep links."""
    index_path = site_dir / "index.html"
    index_html = index_path.read_text(encoding="utf-8")
    route_html = index_html.replace("<head>", '<head>\n    <base href="../">', 1)
    if route_html == index_html:
        raise ValueError(f"could not add route base URL to {index_path}")
    routes_written = 0
    for series_id in sorted(series_ids):
        if series_id == "all":
            continue
        if "/" in series_id or series_id in {".", ".."}:
            raise ValueError(f"invalid category route {series_id!r}")
        route_path = site_dir / series_id / "index.html"
        route_path.parent.mkdir(parents=True, exist_ok=True)
        route_path.write_text(route_html, encoding="utf-8")
        routes_written += 1
    print(f"wrote {routes_written} category routes")


def main() -> None:
    args = parse_args()
    if args.start_date.weekday() != 0 or args.fit_start_date.weekday() != 0:
        raise SystemExit("--start-date and --fit-start-date must be Mondays")
    if args.refresh_lookback_weeks < 1:
        raise SystemExit("--refresh-lookback-weeks must be at least 1")
    if args.api_max_retries < 0:
        raise SystemExit("--api-max-retries must not be negative")
    if args.api_retry_backoff_seconds < 0:
        raise SystemExit("--api-retry-backoff-seconds must not be negative")
    newest_complete_week = latest_complete_week(args.today)
    if args.refresh_feed == "oai" and not args.skip_api_refresh and args.today.weekday() == 0:
        newest_complete_week -= dt.timedelta(days=7)
    existing = load_existing(args.output)
    if args.counts_csv is not None:
        weeks, counts = load_counts_csv(args.counts_csv, args.start_date, newest_complete_week)
        seed_latest_week = weeks[-1]
        if not args.skip_api_refresh:
            extend_weeks(weeks, counts, newest_complete_week)
        source_mode = "weekly_counts_csv"
    elif args.source.exists():
        weeks, counts = load_from_source(args.source, args.start_date, newest_complete_week)
        seed_latest_week = newest_complete_week
        source_mode = "metadata_snapshot"
    elif existing is not None:
        weeks, counts = existing
        seed_latest_week = weeks[-1]
        if not args.skip_api_refresh:
            extend_weeks(weeks, counts, newest_complete_week)
        source_mode = "existing_site_json"
    else:
        raise SystemExit(
            f"missing {args.source} and no existing site data at {args.output}; "
            "one of them is required"
        )

    lookback_start = max(
        weeks[0],
        newest_complete_week - dt.timedelta(days=7 * (args.refresh_lookback_weeks - 1)),
    )
    if source_mode in {"existing_site_json", "weekly_counts_csv"}:
        seed_lookback_start = max(
            weeks[0],
            seed_latest_week - dt.timedelta(days=7 * (args.refresh_lookback_weeks - 1)),
        )
        first_refresh_week = min(lookback_start, seed_lookback_start)
    else:
        first_refresh_week = lookback_start
    existing_stats = {}
    if source_mode == "existing_site_json" and args.output.is_file():
        existing_stats = json.loads(args.output.read_text(encoding="utf-8")).get("api_refresh", {})
    if not args.skip_api_refresh and args.refresh_feed == "oai":
        cutover = parse_iso_date(existing_stats["oai_history_start"]) if "oai_history_start" in existing_stats else (
            seed_latest_week + dt.timedelta(days=7) if existing is not None and source_mode == "existing_site_json" else first_refresh_week
        )
        api_stats = refresh_from_oai(
            weeks, counts, max(first_refresh_week, cutover), newest_complete_week, args.today,
            args.api_sleep_seconds, args.api_max_retries, args.api_retry_backoff_seconds,
        )
        api_stats["oai_history_start"] = cutover.isoformat()
    elif not args.skip_api_refresh:
        api_stats = refresh_from_api(
            weeks,
            counts,
            first_refresh_week,
            newest_complete_week,
            args.api_sleep_seconds,
            args.api_max_retries,
            args.api_retry_backoff_seconds,
        )
        if "oai_history_start" in existing_stats and source_mode == "existing_site_json":
            api_stats["oai_history_start"] = existing_stats["oai_history_start"]
    else:
        api_stats = {"refreshed_weeks": [], "api_unique_entries_fetched": 0}
        if "oai_history_start" in existing_stats and source_mode == "existing_site_json":
            api_stats["oai_history_start"] = existing_stats["oai_history_start"]
    api_stats["source_mode"] = source_mode
    write_site_data(args.output, weeks, counts, args, api_stats)
    site_dir = args.output.parent.parent
    if (site_dir / "index.html").exists():
        write_category_routes(
            site_dir,
            [series_id for series_id, values in counts.items() if sum(values) > 0],
        )
    else:
        print(f"skipped category routes: missing {site_dir / 'index.html'}")


if __name__ == "__main__":
    main()
