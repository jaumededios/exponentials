import copy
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


def paper(identifier='2611.00001v1', published='2026-11-02', categories=('math.CA',)):
    entry = ET.Element(builder.ATOM_NS + 'entry')
    ET.SubElement(entry, builder.ATOM_NS + 'id').text = f'https://arxiv.org/abs/{identifier}'
    ET.SubElement(entry, builder.ATOM_NS + 'published').text = published + 'T12:00:00Z'
    for category in categories:
        ET.SubElement(entry, builder.ATOM_NS + 'category', {'term': category})
    return entry


def feed(total, start=0, entries=()):
    root = ET.Element(builder.ATOM_NS + 'feed')
    if total is not None:
        ET.SubElement(root, builder.OPENSEARCH_NS + 'totalResults').text = str(total)
    ET.SubElement(root, builder.OPENSEARCH_NS + 'startIndex').text = str(start)
    root.extend(entries)
    return io.BytesIO(ET.tostring(root))


class PaginationTests(unittest.TestCase):
    def fetch(self, responses, **kwargs):
        with (
            mock.patch.object(builder.urllib.request, 'urlopen', side_effect=responses) as urlopen,
            mock.patch.object(builder.time, 'sleep'),
        ):
            entries = builder.fetch_query('cat:math*', 0, max_retries=0, batch_size=2, **kwargs)
        return entries, urlopen

    def test_short_pages_continue_at_actual_offset(self):
        entries, urlopen = self.fetch([
            feed(3, 0, [paper('1v1')]),
            feed(3, 1, [paper('2v1'), paper('3v1')]),
        ])
        self.assertEqual(len(entries), 3)
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(urlopen.call_args.args[0].full_url).query)
        self.assertEqual(query['start'], ['1'])

    def test_empty_page_before_end_fails(self):
        with self.assertRaises(builder.IncompleteApiResponse):
            self.fetch([feed(3, 0, [paper('1v1')]), feed(3, 1)])

    def test_missing_or_invalid_total_fails(self):
        for total in (None, 'unknown', -1):
            with self.subTest(total=total), self.assertRaises(builder.IncompleteApiResponse):
                self.fetch([feed(total)])

    def test_changed_total_fails(self):
        with self.assertRaises(builder.IncompleteApiResponse):
            self.fetch([feed(3, 0, [paper('1v1')]), feed(2, 1, [paper('2v1')])])

    def test_wrong_offset_fails(self):
        with self.assertRaises(builder.IncompleteApiResponse):
            self.fetch([feed(3, 0, [paper('1v1')]), feed(3, 0, [paper('2v1')])])

    def test_repeated_papers_across_pages_fail(self):
        with self.assertRaises(builder.IncompleteApiResponse):
            self.fetch([feed(2, 0, [paper('1v1')]), feed(2, 1, [paper('1v2')])])

    def test_duplicate_papers_within_page_fail(self):
        with self.assertRaises(builder.IncompleteApiResponse):
            self.fetch([feed(2, 0, [paper(), paper()])])

    def test_invalid_entry_fails(self):
        for entry in (paper(published='invalid'), paper(categories=()), ET.Element(builder.ATOM_NS + 'entry')):
            with self.subTest(entry=ET.tostring(entry)), self.assertRaises(builder.IncompleteApiResponse):
                self.fetch([feed(1, 0, [entry])])

    def test_missing_total_is_retried_then_validated(self):
        with (
            mock.patch.object(builder.urllib.request, 'urlopen', side_effect=[feed(None), feed(1, 0, [paper()])]),
            mock.patch.object(builder.time, 'sleep') as sleep,
        ):
            entries = builder.fetch_query('cat:math*', 0, max_retries=1)
        self.assertEqual(len(entries), 1)
        sleep.assert_called_once_with(15)

    def test_exhausted_large_request_reduces_batch_size(self):
        failure = urllib.error.HTTPError('https://export.arxiv.org/api/query', 500, 'error', {}, None)
        with (
            mock.patch.object(builder.urllib.request, 'urlopen', side_effect=[failure, feed(1, 0, [paper()])]) as urlopen,
            mock.patch.object(builder.time, 'sleep'),
        ):
            entries = builder.fetch_query('cat:math*', 0, max_retries=0)
        self.assertEqual(len(entries), 1)
        sizes = [urllib.parse.parse_qs(urllib.parse.urlsplit(c.args[0].full_url).query)['max_results'][0] for c in urlopen.call_args_list]
        self.assertEqual(sizes, ['500', '250'])

    def test_smaller_request_keeps_prior_pages_and_offset(self):
        failure = urllib.error.HTTPError('https://export.arxiv.org/api/query', 500, 'error', {}, None)
        with (
            mock.patch.object(builder.urllib.request, 'urlopen', side_effect=[feed(2, 0, [paper('1v1')]), failure, feed(2, 1, [paper('2v1')])]) as urlopen,
            mock.patch.object(builder.time, 'sleep'),
        ):
            entries = builder.fetch_query('cat:math*', 0, max_retries=0)
        self.assertEqual([builder.entry_id(entry) for entry in entries], ['1', '2'])
        parameters = [urllib.parse.parse_qs(urllib.parse.urlsplit(c.args[0].full_url).query) for c in urlopen.call_args_list]
        self.assertEqual([p['start'][0] for p in parameters], ['0', '1', '1'])
        self.assertEqual(parameters[-1]['max_results'], ['250'])

    def test_empty_valid_feed_is_not_an_error(self):
        entries, _ = self.fetch([feed(0)])
        self.assertEqual(entries, [])


class RefreshTests(unittest.TestCase):
    def setUp(self):
        self.weeks = [dt.date(2026, 10, 26), dt.date(2026, 11, 2), dt.date(2026, 11, 9)]
        self.counts = {'all': [10, 20, 30], 'math.CA': [1, 2, 3], 'math.CO': [4, 5, 6]}

    def refresh(self, first=1, last=2):
        return builder.refresh_from_api(self.weeks, self.counts, self.weeks[first], self.weeks[last], 0, 0, 0)

    def test_bounded_weekly_queries_and_alias_deduplication(self):
        responses = [
            [paper(categories=('math.CA', 'math.MP'))],
            [paper('2611.00001v2', categories=('math-ph', 'math.CO'))],
            [paper('2611.00002v1', '2026-11-09', ('math.CA',))],
            [],
        ]
        with mock.patch.object(builder, 'fetch_query', side_effect=responses) as fetch, mock.patch.object(builder.time, 'sleep'):
            stats = self.refresh()
        self.assertEqual(self.counts, {'all': [10, 1, 1], 'math.CA': [1, 1, 1], 'math.CO': [4, 1, 0], 'math.MP': [0, 1, 0]})
        queries = [call.args[0] for call in fetch.call_args_list]
        self.assertEqual(queries, [
            'cat:math* AND submittedDate:[202611020000 TO 202611090000]',
            '(cat:math-ph OR cat:cs.IT OR cat:stat.TH OR cat:cs.NA) AND submittedDate:[202611020000 TO 202611090000]',
            'cat:math* AND submittedDate:[202611090000 TO 202611160000]',
            '(cat:math-ph OR cat:cs.IT OR cat:stat.TH OR cat:cs.NA) AND submittedDate:[202611090000 TO 202611160000]',
        ])
        self.assertEqual(stats['api_unique_entries_fetched'], 2)

    def test_final_sunday_minute_is_counted_and_next_midnight_is_excluded(self):
        sunday = paper('1v1', '2026-11-08')
        sunday.find(builder.ATOM_NS + 'published').text = '2026-11-08T23:59:59Z'
        midnight = paper('2v1', '2026-11-09')
        midnight.find(builder.ATOM_NS + 'published').text = '2026-11-09T00:00:00Z'
        with (
            mock.patch.object(builder, 'fetch_query', side_effect=[[sunday, midnight], [], [midnight], []]),
            mock.patch.object(builder.time, 'sleep'),
        ):
            stats = self.refresh()
        self.assertEqual(self.counts['all'], [10, 1, 1])
        self.assertEqual(stats['api_unique_entries_fetched'], 2)

    def test_failure_leaves_all_seed_counts_untouched(self):
        original = copy.deepcopy(self.counts)
        with (
            mock.patch.object(builder, 'fetch_query', side_effect=[[paper()], [], TimeoutError('failed second week')]),
            mock.patch.object(builder.time, 'sleep'),
            self.assertRaises(TimeoutError),
        ):
            self.refresh()
        self.assertEqual(self.counts, original)

    def test_wrong_date_does_not_zero_seed(self):
        original = copy.deepcopy(self.counts)
        with (
            mock.patch.object(builder, 'fetch_query', side_effect=[[paper(published='2026-10-30')], []]),
            mock.patch.object(builder.time, 'sleep'),
            self.assertRaises(builder.IncompleteApiResponse),
        ):
            self.refresh(last=1)
        self.assertEqual(self.counts, original)

    def test_legacy_and_version_identifiers(self):
        self.assertEqual(builder.entry_id(paper('math/0501234v2')), 'math/0501234')
        self.assertEqual(builder.entry_id(paper('2611.00001v2')), '2611.00001')

    def test_fit_excludes_week_straddling_cutoff_and_retains_all_counts(self):
        weeks = builder.week_range(dt.date(2026, 9, 7), dt.date(2026, 10, 5))
        counts = {'all': [10, 20, 30, 4000, 5000]}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'series.json'
            with mock.patch('sys.argv', ['build', '--random-starts', '0']):
                args = builder.parse_args()
            fitted = {'slow': [1, 2, 3], 'fast': [4, 5, 6], 'total_fit': [5, 7, 9]}
            with mock.patch.object(builder, 'fit_counts', return_value=fitted) as fit:
                builder.write_site_data(path, weeks, counts, args, {})
            payload = json.loads(path.read_text())
            self.assertEqual(fit.call_args.args[1:3], (weeks[:3], counts['all'][:3]))
            self.assertEqual(payload['fit_last_week'], '2026-09-21')
            self.assertEqual(payload['series']['all']['counts'], counts['all'])
            self.assertEqual(payload['series']['all']['total_fit'], [5, 7, 9, None, None])

    def test_output_write_failure_preserves_existing_json(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'series.json'
            path.write_text('original data')
            with mock.patch('sys.argv', ['build', '--fit-end-date', '2027-01-01']):
                args = builder.parse_args()
            with (
                mock.patch.object(builder, 'fit_counts', return_value={'slow': [], 'fast': [], 'total_fit': []}),
                mock.patch.object(Path, 'write_text', side_effect=OSError('disk full')),
                self.assertRaises(OSError),
            ):
                builder.write_site_data(path, self.weeks, self.counts, args, {})
            self.assertEqual(path.read_text(), 'original data')

    def test_latest_week_excludes_current_partial_week(self):
        self.assertEqual(builder.latest_complete_week(dt.date(2026, 11, 10)), dt.date(2026, 11, 2))

    def test_skip_refresh_does_not_claim_zero_filled_weeks_are_fresh(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / 'data' / 'series.json'
            with mock.patch('sys.argv', ['build', '--output', str(output), '--source', str(Path(directory) / 'missing'), '--skip-api-refresh', '--today', '2026-11-10']):
                args = builder.parse_args()
            old_weeks = [dt.date(2026, 9, 7)]
            with (
                mock.patch.object(builder, 'parse_args', return_value=args),
                mock.patch.object(builder, 'load_existing', return_value=(old_weeks, {'all': [2000]})),
                mock.patch.object(builder, 'write_site_data') as write,
            ):
                builder.main()
            self.assertEqual(write.call_args.args[1], [dt.date(2026, 9, 7)])


if __name__ == '__main__':
    unittest.main()
