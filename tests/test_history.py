import copy
import csv
import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts import build_exponentials_site as builder


IDS = sorted(key for key in builder.CATEGORY_LABELS if key == 'all' or key.startswith('math.'))


def row(week, **overrides):
    result = {key: '0' for key in IDS}
    result.update(week_start_utc=week, days_in_scope='7', full_calendar_week='true', provisional='false', all='2')
    result['math.CA'] = '2'
    result.update(overrides)
    return result


class WeeklyCsvTests(unittest.TestCase):
    def load(self, rows, start='2010-01-04', end='2010-01-11', columns=None):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'weekly.csv'
            with path.open('w', newline='') as handle:
                writer = csv.DictWriter(handle, fieldnames=columns or list(rows[0]))
                writer.writeheader()
                writer.writerows(rows)
            return builder.load_counts_csv(path, dt.date.fromisoformat(start), dt.date.fromisoformat(end))

    def test_imports_only_requested_complete_observed_weeks(self):
        weeks, counts = self.load([
            row('2009-12-28', days_in_scope='3', full_calendar_week='false'),
            row('2010-01-04'), row('2010-01-11'),
            row('2010-01-18', days_in_scope='2', full_calendar_week='false', provisional='true'),
        ])
        self.assertEqual(weeks, [dt.date(2010, 1, 4), dt.date(2010, 1, 11)])
        self.assertEqual(counts['all'], [2, 2])
        self.assertEqual(len(counts), 33)

    def test_rejects_invalid_coverage_dates_and_counts(self):
        bad_rows = [
            [row('2010-01-04'), row('2010-01-04')],
            [row('2010-01-04'), row('2010-01-18')],
            [row('2010-01-05')],
            [row('2010-01-11')],
            [row('2010-01-04', provisional='true')],
            [row('2010-01-04', provisional='maybe')],
            [row('2010-01-04', days_in_scope='3', full_calendar_week='false')],
            [row('2010-01-04', days_in_scope='3')],
            [row('2010-01-04', all='1')],
            [row('2010-01-04', all='3')],
        ]
        bad_rows += [[row('2010-01-04', **{'math.CA': value})] for value in ('-1', 'NaN', '1.5', '')]
        for rows in bad_rows:
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                self.load(rows)

    def test_rejects_missing_extra_or_duplicate_columns(self):
        for mode in ('missing', 'extra', 'duplicate'):
            sample = row('2010-01-04')
            if mode == 'missing':
                del sample['math.IT']
            if mode == 'extra':
                sample['cs.IT'] = '0'
            columns = list(sample) + (['math.IT'] if mode == 'duplicate' else [])
            with self.subTest(mode=mode), self.assertRaises(ValueError):
                self.load([sample], columns=columns)


class HistoryAndFitTests(unittest.TestCase):
    def args(self, directory, *extra):
        with mock.patch('sys.argv', ['build', '--source', str(Path(directory) / 'missing'), '--output', str(Path(directory) / 'data/series.json'), '--today', '2026-11-18', *extra]):
            return builder.parse_args()

    def test_normal_refresh_preserves_history_and_catches_up_from_seed(self):
        with tempfile.TemporaryDirectory() as directory:
            args = self.args(directory, "--refresh-feed", "atom")
            weeks = builder.week_range(dt.date(2010, 1, 4), dt.date(2026, 10, 12))
            counts = {'all': list(range(len(weeks)))}
            old = copy.deepcopy(counts)
            with (
                mock.patch.object(builder, 'parse_args', return_value=args),
                mock.patch.object(builder, 'load_existing', return_value=(weeks, counts)),
                mock.patch.object(builder, 'refresh_from_api', return_value={}) as refresh,
                mock.patch.object(builder, 'write_site_data') as write,
            ):
                builder.main()
            self.assertEqual(weeks[0], dt.date(2010, 1, 4))
            self.assertEqual(weeks[-1], dt.date(2026, 11, 9))
            self.assertEqual(counts['all'][:len(old['all'])], old['all'])
            self.assertEqual(refresh.call_args.args[2], dt.date(2026, 9, 28))
            self.assertEqual(write.call_args.args[1][0], dt.date(2010, 1, 4))

    def test_csv_seed_also_catches_up_from_its_last_observed_week(self):
        with tempfile.TemporaryDirectory() as directory:
            args = self.args(directory, '--refresh-feed', 'atom', '--counts-csv', str(Path(directory) / 'weekly.csv'))
            weeks = builder.week_range(dt.date(2010, 1, 4), dt.date(2026, 9, 7))
            with (
                mock.patch.object(builder, 'parse_args', return_value=args),
                mock.patch.object(builder, 'load_counts_csv', return_value=(weeks, {'all': [1] * len(weeks)})),
                mock.patch.object(builder, 'refresh_from_api', return_value={}) as refresh,
                mock.patch.object(builder, 'write_site_data'),
            ):
                builder.main()
            self.assertEqual(refresh.call_args.args[2:], (dt.date(2026, 8, 24), dt.date(2026, 11, 9), 3.1, 5, 15.0))

    def test_fit_inputs_unchanged_early_history_not_fitted_or_extrapolated(self):
        with tempfile.TemporaryDirectory() as directory:
            args = self.args(directory)
            weeks = builder.week_range(dt.date(2010, 1, 4), dt.date(2021, 5, 10))
            offset = weeks.index(dt.date(2021, 5, 3))
            values = [999] * offset + [10, 20]
            fit = {'slow': [1, 2], 'fast': [3, 4], 'total_fit': [4, 6], 'components': [{'unchanged': True}], 'fit_quality': {'rmse': 1}}
            with mock.patch.object(builder, 'fit_counts', return_value=copy.deepcopy(fit)) as fitting:
                builder.write_site_data(args.output, weeks, {'all': values}, args, {})
            self.assertEqual(fitting.call_args.args[1:3], (weeks[offset:], [10, 20]))
            output = json.loads(args.output.read_text())
            self.assertEqual(output['start_date'], '2010-01-04')
            self.assertEqual(output['fit_start_date'], '2021-05-03')
            self.assertEqual(output['default_view_start_date'], '2021-05-03')
            for key in ('slow', 'fast', 'total_fit'):
                self.assertEqual(output['series']['all'][key], [None] * offset + fit[key])
            self.assertEqual(output['series']['all']['components'], fit['components'])

    def test_skip_refresh_does_not_extend_csv_seed(self):
        with tempfile.TemporaryDirectory() as directory:
            args = self.args(directory, '--counts-csv', 'weekly.csv', '--skip-api-refresh')
            weeks = [dt.date(2010, 1, 4), dt.date(2010, 1, 11)]
            with (
                mock.patch.object(builder, 'parse_args', return_value=args),
                mock.patch.object(builder, 'load_counts_csv', return_value=(weeks, {'all': [1, 2]})),
                mock.patch.object(builder, 'write_site_data') as write,
                mock.patch.object(builder, 'refresh_from_api') as refresh,
            ):
                builder.main()
            refresh.assert_not_called()
            self.assertEqual(write.call_args.args[1], weeks)

    def test_real_fits_equal_old_window_when_early_history_is_added(self):
        with tempfile.TemporaryDirectory() as directory:
            args = self.args(directory, '--random-starts', '1', '--max-nfev', '50')
            weeks = builder.week_range(dt.date(2010, 1, 4), dt.date(2021, 6, 7))
            offset = weeks.index(builder.DEFAULT_FIT_START)
            recent = [10, 13, 11, 15, 12, 17]
            expected = builder.fit_counts('all', weeks[offset:], recent, args.seed, args.random_starts, args.max_nfev, args.max_slow_rate_per_year, args.max_fast_rate_per_year)
            builder.write_site_data(args.output, weeks, {'all': [9999] * offset + recent}, args, {})
            actual = json.loads(args.output.read_text())['series']['all']
            for key in ('slow', 'fast', 'total_fit'):
                self.assertEqual(actual[key][offset:], expected[key])
            self.assertEqual(actual['components'], expected['components'])
            self.assertEqual(actual['fit_quality'], expected['fit_quality'])


if __name__ == '__main__':
    unittest.main()
