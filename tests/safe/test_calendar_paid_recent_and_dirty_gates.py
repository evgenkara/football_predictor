"""One offline regression gate for the calendar and independent collectors.

Run: python -m unittest tests.safe.test_calendar_paid_recent_and_dirty_gates
No network, production DB, provider calls, or systemd writes.
"""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from data_collector.api_football.archive_policy import BUDGETS
from data_collector.api_football.paid_quota_policy import (
    share_floor,
)
from data_collector.api_football.quota import DailyQuota, QuotaPaused


REPO = Path(__file__).resolve().parents[2]
EXCLUDE_ODDS = ":(exclude)data_collector/management/commands/collect_api_football_odds.py"
EXCLUDE_ARTIFACTS = ":(exclude)artifacts/**"
BUDGETS_PAID = {**BUDGETS, "match_center": 6500}


class RecentCalendarPaidBudgetTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.ledger = Path(self.temp.name) / "quota.json"
        self.today = datetime.now(timezone.utc).date().isoformat()
        self.env = patch.dict(os.environ, {"API_FOOTBALL_DAILY_LIMIT": "75000"})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.base = {
            "day": self.today,
            "remaining": 25285,
            "confirmed_api_limit": 75000,
            "quota_status_baselined_day": self.today,
            "used": {
                "full_archive": 10000,
                "player_career": 10000,
                "match_center": 1047,
                "odds": 287,
            },
        }

    def put(self, **overrides):
        state = {**self.base, **overrides}
        self.ledger.write_text(json.dumps(state))
        return state

    def new_quota(self, consumer="recent"):
        return DailyQuota(self.ledger, consumer, BUDGETS_PAID)

    def test_calendar_recent_uses_own_budget_below_player_floor(self):
        state = self.put()
        own_floor = share_floor(
            state, exempt="recent", protect_players=False, protect_calendar=True,
        )
        player_floor = share_floor(state, exempt="recent")
        self.assertLess(own_floor, state["remaining"])
        self.assertGreater(player_floor, state["remaining"])
        day, remaining = self.new_quota().charge(500)
        self.assertEqual(day, self.today)
        self.assertEqual(remaining, 25284)
        after = json.loads(self.ledger.read_text())
        self.assertEqual(after["used"]["recent"], 1)
        self.assertEqual(after["used"]["player_career"], 10000)
        self.assertNotIn("calendar", after["used"])

    def test_recent_daily_cap_stays_400(self):
        state = self.put(used={**self.base["used"], "recent": 400})
        with self.assertRaises(QuotaPaused) as failure:
            self.new_quota().charge(500)
        self.assertEqual(failure.exception.reason, "consumer_daily_budget")
        self.assertEqual(json.loads(self.ledger.read_text()), state)

    def test_recent_cannot_spend_live_calendar_or_safety_reserves(self):
        floor = share_floor(
            self.base, exempt="recent", protect_players=False, protect_calendar=True,
        )
        state = self.put(remaining=floor)
        with self.assertRaises(QuotaPaused) as failure:
            self.new_quota().charge(500)
        self.assertEqual(failure.exception.reason, "daily_reserve")
        self.assertEqual(json.loads(self.ledger.read_text()), state)

    def test_an_unverified_paid_tier_still_blocks(self):
        self.put(quota_status_baselined_day="2026-11-06")
        with self.assertRaises(QuotaPaused) as failure:
            self.new_quota().charge(500)
        self.assertEqual(failure.exception.reason, "provider_tier_unverified")

    def test_provider_header_hold_still_blocks(self):
        self.put(quota_header_hold={"day": self.today})
        with self.assertRaises(QuotaPaused) as failure:
            self.new_quota().charge(500)
        self.assertEqual(failure.exception.reason, "provider_header_anomaly")

    def test_noncalendar_legacy_consumers_keep_player_reservation(self):
        self.put()
        with self.assertRaises(QuotaPaused) as failure:
            self.new_quota("predictions").charge(500)
        self.assertEqual(failure.exception.reason, "daily_reserve")


class CalendarOnlyCommandContractTests(unittest.TestCase):
    def test_recovery_switch_skips_extra_days_and_finished_details(self):
        source = (
            REPO / "data_collector/management/commands/sync_api_football_recent.py"
        ).read_text()
        self.assertIn('parser.add_argument(\\n            "--calendar-only"', source)
        self.assertIn('days = required_days  # One request per required UTC date', source)
        self.assertIn('[] if options["calendar_only"]', source)
        self.assertIn('if options["calendar_only"] and not options["upcoming_local_days"]', source)


class IndependentCollectorGitGuardTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        def git(*args):
            return subprocess.run(
                ["git", "-C", str(self.root), *args], check=True,
                text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            ).stdout.strip()
        self.git = git
        git("init", "-q")
        git("config", "user.email", "ci@example.invalid")
        git("config", "user.name", "Offline Test")
        for name in (
            "artifacts/model_arena/current_day_status.json",
            "data_collector/management/commands/collect_api_football_odds.py",
            "provider_data/product_delivery.py",
        ):
            f = self.root / name
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text("tracked\\n")
        git("add", ".")
        git("commit", "-qm", "baseline")

    def status_guard(self):
        return self.git(
            "status", "--porcelain", "--untracked-files=no", "--",
            ".", EXCLUDE_ARTIFACTS, EXCLUDE_ODDS,
        )

    def test_wrappers_use_the_same_narrow_odds_exclusion(self):
        for name in (
            "scripts/magicscore_nonodds_sources_cycle.sh",
            "scripts/magicscore_bsd_history_auto_push.sh",
        ):
            with self.subTest(name=name):
                source = (REPO / name).read_text()
                self.assertIn(EXCLUDE_ARTIFACTS, source)
                self.assertIn(EXCLUDE_ODDS, source)

    def test_unrelated_odds_and_model_artifacts_are_allowed(self):
        for name in (
            "artifacts/model_arena/current_day_status.json",
            "data_collector/management/commands/collect_api_football_odds.py",
        ):
            (self.root / name).write_text("dirty\\n")
        self.assertEqual(self.status_guard(), "")

    def test_dirty_provider_exporter_still_blocks(self):
        (self.root / "provider_data/product_delivery.py").write_text("dirty\\n")
        self.assertIn("provider_data/product_delivery.py", self.status_guard())


if __name__ == "__main__":
    unittest.main()
