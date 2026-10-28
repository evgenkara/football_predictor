"""Tests for read-only Nginx report; no Django or network needed."""

import gzip
from datetime import date
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from magicscore_traffic_report import analyze, expand_logs, public_page, search_engine  # noqa E402


def line(ip, day, time, path, *, ua="Mozilla/5.0 TestBrowser", referer="-", method="GET", status="200"):
    return (f'{ip} - - [{day}:{time} +0300] "{method} {path} HTTP/1.1" {status} 123 '
            f'"{referer}" "{ua}"\n')


class ServerTrafficReportTests(unittest.TestCase):
    def test_combined_plain_and_gzip_filters_privacy_and_daily(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            daily = root / "access.log"
            old = root / "access.log.1.gz"
            daily.write_text("".join([
                line("198.51.100.1", "21/Oct/2026", "08:01:00", "/", referer="https://www.google.com/search?q=test"),
                line("198.51.100.1", "21/Oct/2026", "08:02:00", "/match/123/?token=PRIVATE"),
                line("198.51.100.1", "21/Oct/2026", "09:04:00", "/team/1/arsenal/"),
                line("198.51.100.3", "21/Oct/2026", "08:05:00", "/", ua="Googlebot/2.1"),
                line("198.51.100.1", "21/Oct/2026", "09:10:00", "/static/a.css"),
                line("198.51.100.1", "21/Oct/2026", "09:11:00", "/admin/"),
                line("198.51.100.1", "21/Oct/2026", "09:12:00", "/api/v1/matches"),
                line("198.51.100.1", "21/Oct/2026", "09:13:00", "/", status="301"),
                line("198.51.100.1", "21/Oct/2026", "09:14:00", "/", method="POST"),
            ]), encoding="utf-8")
            with gzip.open(old, "wt", encoding="utf-8") as out:
                out.write(line("203.0.113.5", "20/Oct/2026", "19:04:00", "/player/1/", referer="https://www.bing.com/search"))
            report = analyze(expand_logs([str(root / "access.log*")]), date(2026, 10, 20), date(2026, 10, 21))
            self.assertEqual(report["summary"]["page_views"], 4)
            self.assertEqual(report["summary"]["google_referrer_page_views"], 1)
            self.assertEqual(report["summary"]["estimated_unique_visitors"], 2)
            self.assertEqual(report["summary"]["estimated_sessions"], 3)
            self.assertEqual(report["summary"]["filtered_bot_requests"], 1)
            self.assertTrue(any(row["path"] == "/match/123/" for row in report["top_pages"]))
            self.assertFalse(any("PRIVATE" in str(row) for row in report["top_pages"]))

    def test_sessions_do_not_depend_on_rotation_order(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "access.log").write_text(
                line("198.51.100.1", "21/Oct/2026", "08:10:00", "/"),
                encoding="utf-8",
            )
            (root / "access.log.1").write_text(
                line("198.51.100.1", "21/Oct/2026", "08:00:00", "/"),
                encoding="utf-8",
            )
            report = analyze(
                expand_logs([str(root / "access.log*")]),
                date(2026, 10, 21),
                date(2026, 10, 21),
            )
            self.assertEqual(report["summary"]["estimated_sessions"], 1)

    def test_range_boundaries_and_no_logs(self):
        with TemporaryDirectory() as temp:
            log = Path(temp) / "access.log"
            log.write_text(line("198.51.100.1", "02/Oct/2026", "11:00:00", "/"), encoding="utf-8")
            result = analyze([log], date(2026, 10, 3), date(2026, 10, 4))
            self.assertEqual(result["summary"]["page_views"], 0)
            self.assertEqual(result["log_coverage"]["first_day"], "2026-10-02")
            with self.assertRaises(ValueError):
                expand_logs([str(Path(temp) / "none*")])
            with self.assertRaises(ValueError):
                analyze([log], date(2026, 10, 5), date(2026, 10, 4))

    def test_host_matching_and_page_filtering(self):
        self.assertEqual(search_engine("https://www.google.com.ua/search"), "google")
        self.assertIsNone(search_engine("https://notgoogle.com/search"))
        self.assertEqual(search_engine("https://duckduckgo.com/?q=x"), "duckduckgo")
        self.assertFalse(public_page("/.env"))
        self.assertFalse(public_page("/api/v1/matches/"))
        self.assertFalse(public_page("/account/reset/secret/token/"))
        self.assertFalse(public_page("/tiktok/oauth/callback/"))
        self.assertTrue(public_page("/match/123"))


if __name__ == "__main__":
    unittest.main()
