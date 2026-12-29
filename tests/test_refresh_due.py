import datetime as dt
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from refresh_due import decision, newest_refreshable_week

DATA = b'{"latest_complete_week":"2026-12-07"}'


class RefreshDueTests(unittest.TestCase):
    def test_wait_for_monday_lag(self):
        self.assertEqual(newest_refreshable_week(dt.date(2026, 12, 14)), dt.date(2026, 11, 30))
        self.assertEqual(newest_refreshable_week(dt.date(2026, 12, 15)), dt.date(2026, 12, 7))

    def test_stale_commit_refreshes_and_deploys(self):
        self.assertEqual(decision("schedule", dt.date(2026, 12, 22), DATA, None), (True, True))

    def test_recover_missed_deployment_without_harvesting_again(self):
        self.assertEqual(decision("schedule", dt.date(2026, 12, 15), DATA, lambda: b"old"), (False, True))

    def test_fresh_commit_and_deployment_are_noop(self):
        self.assertEqual(decision("schedule", dt.date(2026, 12, 15), DATA, lambda: DATA), (False, False))

    def test_thursday_reaudits_a_fresh_tuesday_commit(self):
        data = b'{"latest_complete_week":"2026-12-07","api_refresh":{"oai_datestamps_through":"2026-12-15"}}'
        self.assertEqual(decision("schedule", dt.date(2026, 12, 17), data, lambda: data), (True, True))
        final = data.replace(b"2026-12-15", b"2026-12-17")
        self.assertEqual(decision("schedule", dt.date(2026, 12, 17), final, lambda: final), (False, False))

    def test_transport_error_keeps_redeploy_path(self):
        def fail():
            raise TimeoutError()
        self.assertEqual(decision("schedule", dt.date(2026, 12, 15), DATA, fail), (False, True))

    def test_manual_and_push_do_not_skip(self):
        for trigger in ("push", "workflow_dispatch"):
            self.assertEqual(decision(trigger, dt.date(2026, 12, 15), DATA, None), (True, True))
