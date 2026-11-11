"""Category aliases must be resolved before selecting the math corpus."""
import datetime as dt
import io
import json
import tempfile
import unittest
import urllib.error
import urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

from scripts import build_exponentials_site as builder


ALIASES = {'math-ph': 'math.MP', 'cs.IT': 'math.IT', 'stat.TH': 'math.ST', 'cs.NA': 'math.NA'}
WEEK = dt.date(2026, 11, 2)


def paper(identifier, categories):
    entry = ET.Element(builder.ATOM_NS + 'entry')
    ET.SubElement(entry, builder.ATOM_NS + 'id').text = 'https://arxiv.org/abs/' + identifier
    ET.SubElement(entry, builder.ATOM_NS + 'published').text = '2026-11-03T12:00:00Z'
    for category in categories:
        ET.SubElement(entry, builder.ATOM_NS + 'category', {'term': category})
    return entry


def response(entry):
    root = ET.Element(builder.ATOM_NS + 'feed')
    ET.SubElement(root, builder.OPENSEARCH_NS + 'totalResults').text = '1'
    ET.SubElement(root, builder.OPENSEARCH_NS + 'startIndex').text = '0'
    root.append(entry)
    return io.BytesIO(ET.tostring(root))


class CategoryAliasTests(unittest.TestCase):
    def test_canonicalization_and_filtering_of_every_alias(self):
        for alias, canonical in ALIASES.items():
            with self.subTest(alias=alias):
                self.assertEqual(builder.canonical_category(alias), canonical)
                self.assertEqual(builder.math_categories(alias), [canonical])
                self.assertEqual(builder.entry_categories(paper('2611.00001v1', [alias])), [canonical])

    def test_alias_canonical_and_repeated_categories_count_once(self):
        for alias, canonical in ALIASES.items():
            categories = [alias, canonical, alias, canonical, 'cs.AI', 'stat.ML']
            with self.subTest(alias=alias):
                self.assertEqual(builder.math_categories(' '.join(categories)), [canonical])
                self.assertEqual(builder.entry_categories(paper('2611.00001v1', categories)), [canonical])
        self.assertEqual(builder.math_categories('cs.AI stat.ML physics.optics'), [])

    def test_alias_only_api_entries_pass_validation(self):
        for alias in ALIASES:
            with self.subTest(alias=alias), mock.patch.object(
                builder.urllib.request, 'urlopen', return_value=response(paper('2611.00001v1', [alias]))
            ), mock.patch.object(builder.time, 'sleep'):
                entries = builder.fetch_query('cat:' + alias, 0, batch_size=1, max_retries=0)
                self.assertEqual(len(entries), 1)
                self.assertEqual(builder.entry_categories(entries[0]), [ALIASES[alias]])

    def test_snapshot_aliases_and_mixed_crosslists_count_union_once(self):
        records = [
            {'categories': 'cs.IT math.IT math.CA cs.NA math.NA', 'update_date': '2026-11-03'},
            {'categories': 'stat.TH math.ST math-ph math.MP', 'update_date': '2026-11-04'},
            {'categories': 'cs.AI stat.ML', 'update_date': '2026-11-04'},
        ]
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'metadata.json'
            source.write_text('\n'.join(json.dumps(record) for record in records))
            weeks, counts = builder.load_from_source(source, WEEK, WEEK)
        self.assertEqual(weeks, [WEEK])
        self.assertEqual(counts, {'all': [2], 'math.IT': [1], 'math.CA': [1], 'math.NA': [1], 'math.ST': [1], 'math.MP': [1]})

    def test_same_paper_across_queries_merges_categories_without_double_counting(self):
        entries = [
            [paper('2611.00001v1', ['math.CA', 'cs.IT', 'math.IT'])],
            [paper('2611.00001v2', ['cs.IT', 'stat.TH', 'cs.NA', 'math-ph', 'math.MP'])],
        ]
        counts = {'all': [99], 'math.CA': [99]}
        with mock.patch.object(builder, 'fetch_query', side_effect=entries), mock.patch.object(builder.time, 'sleep'):
            stats = builder.refresh_from_api([WEEK], counts, WEEK, WEEK, 0, 0, 0)
        self.assertEqual(stats['api_unique_entries_fetched'], 1)
        self.assertEqual(counts, {'all': [1], 'math.CA': [1], 'math.IT': [1], 'math.ST': [1], 'math.NA': [1], 'math.MP': [1]})

    def test_pure_alias_papers_are_captured_by_explicit_coverage_query(self):
        queries = []

        def fetch(query, *args, **kwargs):
            queries.append(query)
            if query.startswith('cat:math* AND '):
                return []  # Pure cs.IT (and other aliases) need not match math*.
            self.assertTrue(query.startswith('(cat:math-ph OR cat:cs.IT OR cat:stat.TH OR cat:cs.NA) AND '))
            return [paper('2611.%05dv1' % index, [alias]) for index, alias in enumerate(ALIASES, 1)]

        counts = {'all': [0]}
        with mock.patch.object(builder, 'fetch_query', side_effect=fetch), mock.patch.object(builder.time, 'sleep'):
            stats = builder.refresh_from_api([WEEK], counts, WEEK, WEEK, 0, 0, 0)
        self.assertEqual(len(queries), 2)
        self.assertTrue(all(query.endswith('submittedDate:[202611020000 TO 202611090000]') for query in queries))
        self.assertEqual(stats['api_unique_entries_fetched'], 4)
        self.assertEqual(counts, {'all': [4], 'math.MP': [1], 'math.IT': [1], 'math.ST': [1], 'math.NA': [1]})


class RateLimitHeaderTests(unittest.TestCase):
    def test_server_retry_after_above_local_cap_is_respected(self):
        failure = urllib.error.HTTPError(
            builder.API_BASE_URL, 429, 'Too Many Requests', {'Retry-After': '600'}, None
        )
        with (
            mock.patch.object(builder.urllib.request, 'urlopen', side_effect=[
                failure, response(paper('2611.00001v1', ['cs.IT']))
            ]) as urlopen,
            mock.patch.object(builder.time, 'sleep') as sleep,
        ):
            entries = builder.fetch_query('cat:cs.IT', 3.1, max_retries=1)
        self.assertEqual(len(entries), 1)
        self.assertEqual(urlopen.call_count, 2)
        sleep.assert_called_once_with(600.0)

    def test_exhausted_page_retry_obeys_final_header_before_shrinking(self):
        first_failure = urllib.error.HTTPError(
            builder.API_BASE_URL, 429, 'Too Many Requests', {'Retry-After': '12'}, None
        )
        final_failure = urllib.error.HTTPError(
            builder.API_BASE_URL, 429, 'Too Many Requests', {'Retry-After': '600'}, None
        )
        with (
            mock.patch.object(builder.urllib.request, 'urlopen', side_effect=[
                first_failure, final_failure, response(paper('2611.00001v1', ['cs.IT']))
            ]) as urlopen,
            mock.patch.object(builder.time, 'sleep') as sleep,
        ):
            entries = builder.fetch_query(
                'cat:cs.IT', 3.1, max_retries=1, retry_backoff_seconds=1
            )
        self.assertEqual(len(entries), 1)
        self.assertEqual(sleep.call_args_list, [mock.call(12.0), mock.call(600.0)])
        parameters = [urllib.parse.parse_qs(urllib.parse.urlsplit(call.args[0].full_url).query)
                      for call in urlopen.call_args_list]
        self.assertEqual([params['max_results'] for params in parameters], [['500'], ['500'], ['250']])
        self.assertEqual([params['start'] for params in parameters], [['0'], ['0'], ['0']])


if __name__ == '__main__':
    unittest.main()
