"""Verified-paid quota priority: T24 product odds vs player career, offline."""
import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from data_collector.api_football.archive_policy import BUDGETS
from data_collector.api_football.paid_quota_policy import (
    BUFFER, CALENDAR_TARGET, MATCH_CENTER, PLAYER_TARGET,
    priority_floor, share_floor,
)
from data_collector.api_football.quota import DailyQuota, QuotaPaused


class PaidT24ProductPriorityTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {"API_FOOTBALL_DAILY_LIMIT": "75000"})
        env.start()
        self.addCleanup(env.stop)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "quota.json"
        self.today = datetime.now(timezone.utc).date().isoformat()
        self.limits = {**BUDGETS, "match_center": MATCH_CENTER}
        self.used = {
            "player_career": 20521,
            "match_center": 2008,
            "full_archive": 20521,
        }
        self.put(remaining=24761)

    def put(self, *, remaining, used=None, **fields):
        state = {
            "day": self.today,
            "remaining": remaining,
            "used": dict(self.used if used is None else used),
            "confirmed_api_limit": 75000,
            "quota_status_baselined_day": self.today,
            **fields,
        }
        self.path.write_text(json.dumps(state))

    def quota(self, consumer):
        return DailyQuota(self.path, consumer, self.limits)

    def read(self):
        return json.loads(self.path.read_text())

    def test_t24_fits_inside_verified_balance_while_player_stalls(self):
        # At this balance T24 may consume its own quota, while the
        # player lane still protects all non-player commitments.
        self.put(remaining=15100)
        state = self.read()
        floor = priority_floor(state, "odds")
        self.assertEqual(floor, (
            BUFFER + CALENDAR_TARGET + (MATCH_CENTER - 2008)
            + (sum(BUDGETS.values()) - BUDGETS["odds"])
        ))
        self.assertEqual(floor, 14092)
        self.assertGreater(priority_floor(state, "player"), state["remaining"])
        self.assertEqual(self.quota("odds").charge(500)[1], 15099)
        self.assertEqual(self.read()["used"]["odds"], 1)
        with self.assertRaisesRegex(QuotaPaused, "daily_reserve"):
            self.quota("odds_retry").charge(500)
        with self.assertRaisesRegex(QuotaPaused, "daily_reserve"):
            self.quota("recent").charge(500)

    def test_exact_hard_floor_blocks_product_odds(self):
        floor = priority_floor(self.read(), "odds")
        self.put(remaining=floor)
        with self.assertRaisesRegex(QuotaPaused, "daily_reserve"):
            self.quota("odds").charge(500)
        self.assertEqual(self.read()["remaining"], floor)

    def test_own_six_hundred_hard_cap_remains(self):
        used = dict(self.used, odds=600)
        self.put(remaining=24761, used=used)
        with self.assertRaisesRegex(QuotaPaused, "consumer_daily_budget"):
            self.quota("odds").charge(500)
        self.assertEqual(self.read()["remaining"], 24761)

    def test_paid_entitlement_requires_same_utc_day_status(self):
        self.put(remaining=24761, quota_status_baselined_day="2026-01-01")
        with self.assertRaisesRegex(QuotaPaused, "provider_tier_unverified"):
            self.quota("odds").charge(500)

    def test_provider_header_anomaly_blocks_everything(self):
        self.put(
            remaining=24761,
            quota_header_hold={"day": self.today, "reason": "invalid_header"},
        )
        with self.assertRaisesRegex(QuotaPaused, "provider_header_anomaly"):
            self.quota("odds").charge(500)

    def test_live_calendar_and_full_safety_reserve_are_protected(self):
        # At this balance T24 may consume its own quota, while the
        # player lane still protects all non-player commitments.
        self.put(remaining=15100)
        state = self.read()
        floor = priority_floor(state, "odds")
        self.assertEqual(floor, share_floor(
            state, exempt="odds", protect_players=False,
        ))
        self.assertGreaterEqual(floor, BUFFER + CALENDAR_TARGET
                                + (MATCH_CENTER - 2008))
        self.assertEqual(BUFFER, 1000)
        self.assertEqual(PLAYER_TARGET, 57200)


if __name__ == "__main__":
    unittest.main()
