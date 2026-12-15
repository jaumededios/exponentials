import datetime as dt
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import build_exponentials_site as build
from oai_refresh import OAI, Record, harvest, records


def page(item, *, token="", cursor=None, total=None, stamp="2026-11-30"):
    count_attrs = "" if cursor is None else f' cursor="{cursor}" completeListSize="{total}"'
    return ET.fromstring(f"""<OAI-PMH xmlns="{OAI[1:-1]}">
      <responseDate>2026-12-02T15:00:00Z</responseDate><ListRecords><record>
      <header><identifier>oai:arXiv.org:{item}</identifier><datestamp>{stamp}</datestamp></header>
      <metadata><arXivRaw xmlns="http://arxiv.org/OAI/arXivRaw/"><id>{item}</id>
        <version version="v1"><date>Sun, 29 Nov 2026 23:59:50 GMT</date></version>
        <version version="v2"><date>Mon, 30 Nov 2026 11:00:00 GMT</date></version>
        <categories>cs.IT math.IT math.AP</categories></arXivRaw></metadata>
      </record><resumptionToken{count_attrs}>{token}</resumptionToken>
      </ListRecords></OAI-PMH>""")


class OaiTests(unittest.TestCase):
    def setUp(self):
        self.start = dt.date(2026, 11, 23)
        self.today = dt.date(2026, 12, 2)

    def test_walk_opaque_tokens_and_use_v1(self):
        pages = iter([page("2611.00001", token="x yz", cursor=0, total=2),
                      page("2611.00002", cursor=1, total=2)])
        urls, pauses = [], []
        def fetch(req):
            urls.append(req.full_url)
            return next(pages)
        found = list(records(self.start, self.today, fetch, lambda: pauses.append(True)))
        self.assertEqual([r.published.isoformat() for r in found], ["2026-11-29"] * 2)
        self.assertIn("metadataPrefix=arXivRaw", urls[0])
        self.assertTrue(urls[1].endswith("verb=ListRecords&resumptionToken=x+yz"))
        self.assertEqual(len(pauses), 1)

    def test_truncated_duplicate_and_out_of_range_fail(self):
        for pages in (
            [page("a", cursor=0, total=2)],
            [page("a", token="next"), page("a")],
            [page("a", stamp="2026-11-22")],
        ):
            with self.subTest(pages=pages), self.assertRaises(ValueError):
                it = iter(pages)
                list(records(self.start, self.today, lambda _: next(it), lambda: None))

    def test_bad_walk_is_discarded_and_restarted_in_disjoint_windows(self):
        pages = iter([
            page("discard-me", stamp="2026-11-30", token="next"),
            page("discard-me", stamp="2026-11-30"),
            page("a", stamp="2026-11-30"),
            page("b", stamp="2026-12-01"),
            page("c", stamp="2026-12-02"),
        ])
        seen_urls = []
        def fetch(req):
            seen_urls.append(req.full_url)
            return next(pages)

        start = dt.date(2026, 11, 30)
        until = dt.date(2026, 12, 2)
        result = list(harvest(start, until, fetch, lambda: None, lambda _: None))
        self.assertEqual([r.identifier for r in result], ["a", "b", "c"])
        self.assertIn("from=2026-11-30&until=2026-11-30", seen_urls[2])
        self.assertIn("from=2026-12-01&until=2026-12-01", seen_urls[3])
        self.assertIn("from=2026-12-02&until=2026-12-02", seen_urls[4])

    def test_repeated_invalid_day_still_fails(self):
        start = dt.date(2026, 11, 30)
        calls = []
        def fetch(req):
            calls.append(req.full_url)
            return page("outside", stamp="2026-11-29")
        with self.assertRaisesRegex(ValueError, "outside"):
            list(harvest(start, start, fetch, lambda: None, lambda _: None))
        self.assertEqual(calls, [calls[0], calls[0]])

    def test_duplicate_between_windows_fails_closed(self):
        start = dt.date(2026, 11, 23)
        until = dt.date(2026, 11, 30)
        pages = iter([page("same", stamp="2026-11-23"), page("same")])
        with self.assertRaisesRegex(ValueError, "moved across windows"):
            list(harvest(start, until, lambda _: next(pages), lambda: None))

    def test_preserve_history_and_apply_canonical_aliases_once(self):
        old = self.start - dt.timedelta(days=7)
        counts = {"all": [20, 0], "math.IT": [7, 0]}
        with patch("oai_refresh.harvest", return_value=[
            Record("a", self.start, "cs.IT math.IT math.AP"),
            Record("b", self.start + dt.timedelta(days=7), "math.AP"),
        ]):
            build.refresh_from_oai([old, self.start], counts, self.start, self.start, self.today, 3, 0, 0)
        self.assertEqual(counts, {"all": [20, 1], "math.IT": [7, 1], "math.AP": [0, 1]})

    def test_harvest_includes_late_announcement_on_run_day(self):
        monday = dt.date(2026, 12, 7)
        tuesday = dt.date(2026, 12, 15)
        with patch("oai_refresh.harvest", return_value=[
            Record("late", monday + dt.timedelta(days=6), "math.AP"),
        ]) as feed:
            build.refresh_from_oai([monday], {"all": [0]}, monday, monday, tuesday, 3, 0, 0)
        self.assertEqual(feed.call_args.args[:2], (monday, tuesday))

    def test_consistent_seed_after_late_failure(self):
        def fail_late():
            yield Record("a", self.start, "math.IT")
            raise ValueError("bad last page")
        counts = {"all": [20], "math.IT": [7]}
        with patch("oai_refresh.harvest", return_value=fail_late()), self.assertRaises(ValueError):
            build.refresh_from_oai([self.start], counts, self.start, self.start, self.today, 3, 0, 0)
        self.assertEqual(counts, {"all": [20], "math.IT": [7]})
