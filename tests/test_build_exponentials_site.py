import io
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from scripts import build_exponentials_site as builder


ATOM_FEED = b"""\
<feed xmlns="http://www.w3.org/2005/Atom"
      xmlns:opensearch="http://a9.com/-/spec/opensearch/1.1/">
  <opensearch:totalResults>0</opensearch:totalResults>
  <opensearch:startIndex>0</opensearch:startIndex>
</feed>
"""


class Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


class ApiRetryTests(unittest.TestCase):
    def test_retries_rate_limit_and_respects_retry_after(self):
        rate_limit = urllib.error.HTTPError(
            "https://export.arxiv.org/api/query",
            429,
            "Too Many Requests",
            {"Retry-After": "12"},
            None,
        )
        with (
            mock.patch.object(
                builder.urllib.request,
                "urlopen",
                side_effect=[rate_limit, Response(ATOM_FEED)],
            ) as urlopen,
            mock.patch.object(builder.time, "sleep") as sleep,
        ):
            entries = builder.fetch_query(
                "cat:math*",
                api_sleep_seconds=0,
                max_retries=2,
                retry_backoff_seconds=1,
            )

        self.assertEqual(entries, [])
        self.assertEqual(urlopen.call_count, 2)
        sleep.assert_called_once_with(12.0)

    def test_does_not_retry_non_transient_http_error(self):
        bad_request = urllib.error.HTTPError(
            "https://export.arxiv.org/api/query",
            400,
            "Bad Request",
            {},
            None,
        )
        with (
            mock.patch.object(
                builder.urllib.request,
                "urlopen",
                side_effect=bad_request,
            ) as urlopen,
            mock.patch.object(builder.time, "sleep") as sleep,
            self.assertRaises(urllib.error.HTTPError),
        ):
            builder.fetch_query("bad query", api_sleep_seconds=0)

        urlopen.assert_called_once()
        sleep.assert_not_called()


class CategoryRouteTests(unittest.TestCase):
    def test_writes_route_page_with_assets_based_at_site_root(self):
        with tempfile.TemporaryDirectory() as directory:
            site_dir = Path(directory)
            source = "<!doctype html>\n<html><head></head><body></body></html>\n"
            (site_dir / "index.html").write_text(source, encoding="utf-8")

            builder.write_category_routes(site_dir, ["all", "math.CA"])

            route = (site_dir / "math.CA" / "index.html").read_text(
                encoding="utf-8"
            )
            self.assertIn('<base href="../">', route)
            self.assertIn("<body></body>", route)
            self.assertFalse((site_dir / "all").exists())


if __name__ == "__main__":
    unittest.main()
