"""Offline tests of daily closed-quota snapshots; no Django DB or API."""
import json
from pathlib import Path
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from data_collector.api_football.quota import DailyQuota
from tempfile import TemporaryDirectory
from django.test import SimpleTestCase

from data_collector.api_football.quota_daily_archive import archive_closed_day


class QuotaDailyArchiveTests(SimpleTestCase):
    def test_real_ledger_rollover_saves_yesterday_without_crediting_paid_quota(self):
        previous = (datetime.now(timezone.utc) - timedelta(days=1)).date().isoformat()
        with TemporaryDirectory() as tmp, patch.dict(
            "os.environ", {"API_FOOTBALL_DAILY_LIMIT": "75000"},
        ):
            path = Path(tmp) / "quota.json"
            path.write_text(json.dumps({
                "day": previous, "remaining": 26000,
                "used": {"match_center": 300, "full_archive": 4200},
                "confirmed_api_limit": 75000,
                "quota_status_baselined_day": previous,
            }))
            ledger = DailyQuota(path, "match_center", {"match_center": 10000})
            with ledger.state() as today:
                self.assertEqual(today["remaining"], 7500)
                self.assertNotIn("confirmed_api_limit", today)
            history = path.parent / "api_football_quota_days" / (previous + ".json")
            saved = json.loads(history.read_text())
            self.assertEqual(saved["remaining"], 26000)
            self.assertEqual(saved["used"]["full_archive"], 4200)

    def test_first_archive_is_exact_and_immutable(self):
        with TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "logs/quota.json"
            first = {
                "day": "2026-10-21", "remaining": 26737,
                "used": {"match_center": 263, "full_archive": 34263,
                         "player_career": 26413, "calendar": 650},
                "confirmed_api_limit": 75000,
                "quota_status_baselined_day": "2026-10-21",
                "quota_header_hold": {"reason": "SECRET_NOT_FOR_REPORT"},
            }
            path = archive_closed_day(ledger, first)
            result = json.loads(path.read_text())
            self.assertEqual(result["used"]["player_career"], 26413)
            self.assertEqual(result["remaining"], 26737)
            self.assertEqual(result["confirmed_api_limit"], 75000)
            self.assertNotIn("quota_header_hold", result)
            self.assertNotIn("SECRET_NOT_FOR_REPORT", path.read_text())
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            second = {**first, "remaining": 123}
            archive_closed_day(ledger, second)
            self.assertEqual(json.loads(path.read_text())["remaining"], 26737)
