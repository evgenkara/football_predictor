"""Offline calendar telemetry contracts: no DB, HTTP or systemd writes."""
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import unittest

from data_collector.services.control_v3 import (
    COLLECTOR_REGISTRY,
    _calendar_coverage,
    attach_data_freshness,
    data_rows,
)


NOW = datetime(2026, 11, 9, 7, 30, tzinfo=timezone.utc)


def marker(start, end, utc_start, utc_end, completed, *, count=15, fixtures=7000):
    return {
        "version": 1, "timezone": "Europe/Kyiv",
        "local_start": start, "local_end": end,
        "utc_start": utc_start, "utc_end": utc_end,
        "successful_date_calls": count,
        "completed_at": completed, "local_db_upcoming": fixtures,
    }


CURRENT = marker(
    "2026-11-10", "2026-11-23", "2026-11-09", "2026-11-23",
    "2026-11-09T07:15:00+00:00", fixtures=5715,
)
OLD = marker(
    "2026-11-08", "2026-11-21", "2026-11-07", "2026-11-21",
    "2026-11-07T07:46:22+00:00", fixtures=5715,
)


class CalendarEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "logs").mkdir()

    def write_marker(self, value):
        (self.root / "logs/api_football_recent_calendar_success.json").write_text(
            json.dumps(value), encoding="utf-8",
        )

    def row(self, name):
        return next(r for r in data_rows(self.root, now=NOW) if r["name"] == name)

    def test_actual_daily_calendar_service_and_timer_are_monitored(self):
        self.assertIn(
            ("calendar", "football-api-unattended.service",
             "football-api-unattended.timer", "scheduled"),
            COLLECTOR_REGISTRY,
        )

    def test_current_kyiv_14_days_are_confirmed_with_real_utc_call_count(self):
        self.write_marker(CURRENT)
        row = self.row("calendar_14d")
        self.assertEqual(row["status"], "confirmed")
        self.assertEqual((row["value"], row["total"]), (15, 15))
        self.assertIn("2026-11-10", row["detail"])
        count = self.row("schedule_upcoming_14d")
        self.assertEqual(count["value"], 5715)
        self.assertEqual(count["provenance"], "recent_calendar_success")
        self.assertEqual(count["observed_at"], CURRENT["completed_at"])

    def test_old_successful_15_of_15_is_not_current_coverage(self):
        self.write_marker(OLD)
        row = self.row("calendar_14d")
        self.assertEqual(row["status"], "missing")
        self.assertIsNone(row["value"])
        self.assertIsNone(row["total"])
        self.assertIn("2026-11-23", row["detail"])
        collector = [{"name": "calendar", "status": "ok",
                      "data_fresh_at": None, "detail": None}]
        attach_data_freshness(collector, self.root, now=NOW)
        self.assertEqual(collector[0]["status"], "stale")
        self.assertIn("2026-11-23", collector[0]["detail"])

    def test_no_marker_never_fabricates_coverage(self):
        row = self.row("calendar_14d")
        self.assertEqual(row["status"], "missing")
        self.assertIsNone(row["total"])

    def test_incomplete_marker_does_not_claim_success(self):
        self.write_marker({**CURRENT, "successful_date_calls": 14})
        self.assertEqual(self.row("calendar_14d")["status"], "missing")

    def test_future_marker_timestamp_is_not_accepted(self):
        bad = {**CURRENT, "completed_at": "2026-11-10T07:30:00+00:00"}
        self.assertFalse(_calendar_coverage(bad, NOW)[0])

    def test_failed_service_status_remains_an_incident(self):
        self.write_marker(OLD)
        collector = [{"name": "calendar", "status": "problem",
                      "data_fresh_at": None, "detail": "systemd result: exit-code"}]
        attach_data_freshness(collector, self.root, now=NOW)
        self.assertEqual(collector[0]["status"], "problem")

    def test_legacy_daily_report_count_is_not_confused_with_vps_or_fresh_marker(self):
        self.write_marker(OLD)
        reports = self.root / "logs/magicscore_provider_daily_reports"
        reports.mkdir()
        (reports / "2026-11-08.json").write_text(json.dumps({
            "sent_at_utc": "2026-11-08T09:00:00+00:00",
            "summary": {"product": {"upcoming_14d": 5572}},
        }))
        row = self.row("schedule_upcoming_14d")
        self.assertEqual(row["value"], 5572)
        self.assertEqual(row["provenance"], "provider_daily_report.summary")
        self.assertIn("не текущее число матчей на VPS", row["detail"])


if __name__ == "__main__":
    unittest.main()
