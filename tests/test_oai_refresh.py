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
        ]), patch.object(build, "audit_atom_week", return_value={"a": ["math.IT", "math.AP"]}):
            build.refresh_from_oai([old, self.start], counts, self.start, self.start, self.today, 3, 0, 0)
        self.assertEqual(counts, {"all": [20, 1], "math.IT": [7, 1], "math.AP": [0, 1]})

    def test_harvest_includes_late_announcement_on_run_day(self):
        monday = dt.date(2026, 12, 7)
        tuesday = dt.date(2026, 12, 15)
        with patch("oai_refresh.harvest", return_value=[
            Record("late", monday + dt.timedelta(days=6), "math.AP"),
        ]) as feed, patch.object(build, "audit_atom_week", return_value={"late": ["math.AP"]}):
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

    def test_confirmed_undercount_repaired_and_ids_deduplicated(self):
        # 34 OAI and 35 Atom papers, of which 34 are shared. The seed of
        # 20 was incomplete. A shared ID uses OAI categories; an Atom-only
        # verified ID is counted exactly once.
        ids = {str(i): ["math.AP"] for i in range(34)}
        atom = {**ids, "late": ["math.IT"]}
        atom["0"] = ["math.NA"]
        records = [Record(key, self.start, "math.AP") for key in ids]
        counts = {"all": [20], "math.AP": [19], "math.IT": [1]}
        with patch("oai_refresh.harvest", return_value=records), patch.object(
            build, "audit_atom_week", return_value=atom
        ):
            stats = build.refresh_from_oai([self.start], counts, self.start, self.start,
                                           self.today, 0, 0, 0)
        self.assertEqual(counts, {"all": [35], "math.AP": [34], "math.IT": [1]})
        self.assertEqual(stats["independent_id_audits"][str(self.start)]["shared"], 34)
        self.assertEqual(stats["independent_id_audits"][str(self.start)]["atom_only"], 1)

    def test_equal_counts_but_different_ids_fail_closed(self):
        records = [Record(str(i), self.start, "math.AP") for i in range(35)]
        atom = {f"different-{i}": ["math.AP"] for i in range(35)}
        counts = {"all": [20], "math.AP": [20]}
        with patch("oai_refresh.harvest", return_value=records), patch.object(
            build, "audit_atom_week", return_value=atom
        ), self.assertRaisesRegex(build.IncompleteApiResponse, "audit disagrees"):
            build.refresh_from_oai([self.start], counts, self.start, self.start,
                                   self.today, 0, 0, 0)
        self.assertEqual(counts, {"all": [20], "math.AP": [20]})

    def test_large_decrease_is_not_accepted_even_if_feeds_agree(self):
        counts = {"all": [30]}
        with patch("oai_refresh.harvest", return_value=[Record("a", self.start, "math.AP")]), patch.object(
            build, "audit_atom_week", return_value={"a": ["math.AP"]}
        ), self.assertRaisesRegex(build.IncompleteApiResponse, "Unexpected decrease"):
            build.refresh_from_oai([self.start], counts, self.start, self.start,
                                   self.today, 0, 0, 0)
        self.assertEqual(counts, {"all": [30]})

    def test_latest_week_always_audited_and_failure_keeps_earlier_repair_atomic(self):
        next_week = self.start + dt.timedelta(days=7)
        today = next_week + dt.timedelta(days=8)
        records = [Record(str(i), self.start, "math.AP") for i in range(30)]
        records += [Record("latest", next_week, "math.AP")]
        counts = {"all": [20, 1]}
        with patch("oai_refresh.harvest", return_value=records), patch.object(
            build, "audit_atom_week", side_effect=[{str(i): ["math.AP"] for i in range(30)}, {}]
        ) as audit, self.assertRaisesRegex(build.IncompleteApiResponse, "audit disagrees"):
            build.refresh_from_oai([self.start, next_week], counts, self.start, next_week,
                                   today, 0, 0, 0)
        self.assertEqual(audit.call_count, 2)
        self.assertEqual(counts, {"all": [20, 1]})

    def test_atom_audit_half_open_daily_windows_and_aliases(self):
        def entry(identifier, published, category):
            element = ET.Element(build.ATOM_NS + "entry")
            ET.SubElement(element, build.ATOM_NS + "id").text = "https://arxiv.org/abs/" + identifier
            ET.SubElement(element, build.ATOM_NS + "published").text = published
            ET.SubElement(element, build.ATOM_NS + "category", {"term": category})
            return element
        midnight = entry("b", "2026-11-24T00:00:00Z", "cs.IT")
        sunday = entry("c", "2026-11-29T23:59:59Z", "math.AP")
        with patch.object(build, "fetch_query", side_effect=[
            [entry("a", "2026-11-23T12:00:00Z", "math-ph"), midnight],
            [midnight], [], [], [], [], [sunday],
        ]) as fetch, patch.object(build.time, "sleep"):
            papers = build.audit_atom_week(self.start, 0, 0, 0)
        self.assertEqual(papers, {"a": ["math.MP"], "b": ["math.IT"], "c": ["math.AP"]})
        self.assertEqual(fetch.call_count, 7)
        self.assertIn("submittedDate:[202611290000 TO 202611300000]", fetch.call_args.args[0])

    def test_small_total_difference_without_id_agreement_is_rejected(self):
        oai = {str(i): ["math.AP"] for i in range(100)}
        atom = {str(i): ["math.AP"] for i in range(98)}
        atom.update({"other-1": ["math.AP"], "other-2": ["math.AP"], "other-3": ["math.AP"],
                     "other-4": ["math.AP"]})
        with self.assertRaises(build.IncompleteApiResponse):
            build.reconcile_week(self.start, oai, atom)

    def test_conflicting_week_across_independent_feeds_fails(self):
        next_week = self.start + dt.timedelta(days=7)
        today = next_week + dt.timedelta(days=8)
        first = {f"a{i}": ["math.AP"] for i in range(30)}
        second = {f"b{i}": ["math.AP"] for i in range(30)}
        records = [Record(key, self.start, "math.AP") for key in first]
        records.extend(Record(key, next_week, "math.AP") for key in second)
        counts = {"all": [30, 30]}
        with patch("oai_refresh.harvest", return_value=records), patch.object(
            build, "audit_atom_week", side_effect=[first, {**second, "a1": ["math.AP"]}]
        ), self.assertRaisesRegex(build.IncompleteApiResponse, "multiple weeks"):
            build.refresh_from_oai([self.start, next_week], counts, self.start, next_week,
                                   today, 0, 0, 0)
        self.assertEqual(counts, {"all": [30, 30]})

    def test_strict_fallback_recovers_late_oai_when_atom_walks_agree(self):
        atom = {str(i): ["math.AP"] for i in range(100)}
        oai = {str(i): ["math.AP"] for i in range(65)}
        verified = {**atom, "100": ["math.IT"]}
        combined, evidence = build.reconcile_week(self.start, oai, atom, lambda: verified)
        self.assertEqual(len(combined), 101)
        self.assertEqual(evidence["mode"], "validated_atom_fallback")
        self.assertEqual(evidence["atom_partitioned_shared"], 100)

    def test_atom_fallback_rejects_disagreeing_partition_or_small_oai_subset(self):
        atom = {str(i): ["math.AP"] for i in range(100)}
        for count, verifier in [
            (65, lambda: {f"other{i}": ["math.AP"] for i in range(100)}),
            (40, lambda: atom),
        ]:
            with self.subTest(count=count), self.assertRaises(build.IncompleteApiResponse):
                build.reconcile_week(self.start, {str(i): ["math.AP"] for i in range(count)},
                                     atom, verifier)

    def test_partitioned_atom_merges_aliases_and_excludes_end(self):
        def entry(identifier, published, category):
            element = ET.Element(build.ATOM_NS + "entry")
            ET.SubElement(element, build.ATOM_NS + "id").text = "https://arxiv.org/abs/" + identifier
            ET.SubElement(element, build.ATOM_NS + "published").text = published
            ET.SubElement(element, build.ATOM_NS + "category", {"term": category})
            return element
        outside = entry("next", "2026-11-30T00:00:00Z", "math.CO")
        with patch.object(build, "fetch_query", side_effect=[
            [entry("a", "2026-11-23T12:00:00Z", "math.AP"), outside],
            [entry("a", "2026-11-23T12:00:00Z", "cs.IT"), entry("b", "2026-11-29T23:59:59Z", "math-ph")],
        ]) as fetch, patch.object(build.time, "sleep"):
            papers = build.audit_atom_week_partitioned(self.start, 0, 0, 0)
        self.assertEqual(papers, {"a": ["math.AP", "math.IT"], "b": ["math.MP"]})
        self.assertEqual(fetch.call_count, 2)
        self.assertIn("submittedDate:[202611230000 TO 202611300000]", fetch.call_args.args[0])
