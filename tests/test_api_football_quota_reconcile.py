"""Offline recovery tests: no provider HTTP, DB access, or shared production ledger."""
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from data_collector.api_football.quota import DailyQuota, QuotaPaused
from scripts.api_football_quota_reconcile import (
    reconcile_one, baseline_once, verified_remaining, alert_outage, notify_recovered,
    repair_stalled_paid_player_pool,
)


def status(used=375, *, limit=7500, active=True):
    return {
        "errors": [],
        "response": {
            "subscription": {"active": active},
            "requests": {"current": used, "limit_day": limit},
        },
    }


class QuotaRecoveryTests(unittest.TestCase):
    def setUp(self):
        # Existing free-tier tests must not depend on the developer's paid
        # entitlement setting in .env. Paid-tier scenarios override locally.
        entitlement = patch.dict(os.environ, {"API_FOOTBALL_DAILY_LIMIT": "7500"})
        entitlement.start()
        self.addCleanup(entitlement.stop)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "api_football_quota.json"
        self.today = datetime.now(timezone.utc).date().isoformat()
        self.quota = DailyQuota(self.path, "match_center", {
            "match_center": 650,
            "odds": 600,
            "odds_retry": 1800,
            "odds_m20": 1200,
        })

    def seed(self, *, hold=True):
        state = {"day": self.today, "remaining": 7499,
                 "used": {"match_center": 1}}
        if hold:
            state["quota_header_hold"] = {
                "day": self.today, "reported_remaining": 5714,
                "reason": "unexplained_drop_over_250",
            }
        self.path.write_text(json.dumps(state))

    def read(self):
        return json.loads(self.path.read_text())

    def test_stalled_paid_pool_rebases_authenticated_status_once(self):
        with patch.dict(os.environ, {"API_FOOTBALL_DAILY_LIMIT": "75000"}):
            quota = DailyQuota(self.path, "match_center", {"match_center": 10000})
            used = {"full_archive": 21503, "player_career": 21503,
                    "match_center": 2383, "odds": 327}
            self.path.write_text(json.dumps({
                "day": self.today, "remaining": 15590, "used": used,
                "confirmed_api_limit": 75000,
                "quota_status_baselined_day": self.today,
            }))
            fetch = Mock(return_value=status(used=24550, limit=75000))
            self.assertEqual(
                repair_stalled_paid_player_pool(quota, fetch),
                ("REPAIRED", 50450),
            )
            self.assertEqual(self.read()["used"], used)
            self.assertEqual(
                repair_stalled_paid_player_pool(quota, fetch)[0],
                "NOT_STALLED",
            )
            fetch.assert_called_once()

    def test_stalled_pool_discounts_concurrent_charges_without_double_counting(self):
        with patch.dict(os.environ, {"API_FOOTBALL_DAILY_LIMIT": "75000"}):
            quota = DailyQuota(self.path, "match_center", {"match_center": 10000})
            self.path.write_text(json.dumps({
                "day": self.today, "remaining": 15590,
                "used": {"full_archive": 21503, "player_career": 21503,
                         "match_center": 2383, "odds": 327},
                "confirmed_api_limit": 75000,
                "quota_status_baselined_day": self.today,
            }))
            def concurrent():
                with quota.state() as state:
                    state["used"]["full_archive"] += 3
                    state["used"]["player_career"] += 3
                return status(used=24550, limit=75000)
            self.assertEqual(
                repair_stalled_paid_player_pool(quota, concurrent),
                ("REPAIRED", 50447),
            )

    def test_stalled_pool_does_not_recredit_without_paid_proof(self):
        with patch.dict(os.environ, {"API_FOOTBALL_DAILY_LIMIT": "75000"}):
            quota = DailyQuota(self.path, "match_center", {"match_center": 10000})
            self.path.write_text(json.dumps({
                "day": self.today, "remaining": 15590,
                "used": {"full_archive": 21503, "player_career": 21503},
            }))
            fetch = Mock(return_value=status(used=24550, limit=75000))
            self.assertEqual(
                repair_stalled_paid_player_pool(quota, fetch)[0],
                "NOT_ELIGIBLE",
            )
            fetch.assert_not_called()

    def test_verified_status_releases_hold_conservatively(self):
        self.seed()
        fetch = Mock(return_value=status())
        result, remaining = reconcile_one(self.quota, fetch)
        self.assertEqual((result, remaining), ("RECOVERED", 5714))
        self.assertEqual(fetch.call_count, 1)
        state = self.read()
        self.assertEqual(state["used"], {"match_center": 1})
        self.assertNotIn("quota_header_hold", state)
        self.assertEqual(self.quota.charge(500)[1], 5713)
        self.quota.observe(self.today, 5712)
        self.assertNotIn("quota_header_hold", self.read())

    def test_no_hold_does_not_call_status(self):
        self.seed(hold=False)
        fetch = Mock(side_effect=AssertionError("No external HTTP allowed"))
        self.assertEqual(reconcile_one(self.quota, fetch)[0], "NO_HOLD")
        fetch.assert_not_called()

    def test_status_accepts_only_the_configured_paid_limit(self):
        with patch.dict(os.environ, {"API_FOOTBALL_DAILY_LIMIT": "75000"}):
            self.assertEqual(
                verified_remaining(status(used=24000, limit=75000)),
                51000,
            )
            with self.assertRaisesRegex(ValueError, "Unexpected provider daily limit"):
                verified_remaining(status(used=10, limit=7500))
            with self.assertRaisesRegex(ValueError, "Unexpected provider daily limit"):
                verified_remaining(status(used=100, limit=100000))

        with patch.dict(os.environ, {"API_FOOTBALL_DAILY_LIMIT": "7500"}):
            self.assertEqual(
                verified_remaining(status(used=1200, limit=7500)), 6300,
            )
            with self.assertRaisesRegex(ValueError, "Unexpected provider daily limit"):
                verified_remaining(status(used=1200, limit=75000))

    def test_paid_status_baseline_is_conservative_and_does_not_invent_quota(self):
        with patch.dict(os.environ, {"API_FOOTBALL_DAILY_LIMIT": "75000"}):
            paid = DailyQuota(
                self.path, "match_center", {"match_center": 650},
            )
            self.path.write_text(json.dumps({
                "day": self.today,
                "remaining": 51000,
                "used": {"match_center": 97, "full_archive": 24000},
                "confirmed_api_limit": 75000,
            }))
            result, remaining = baseline_once(
                paid, lambda: status(used=26000, limit=75000),
            )
            self.assertEqual((result, remaining), ("BASELINED", 49000))
            state = self.read()
            self.assertEqual(state["remaining"], 49000)
            self.assertEqual(state["used"]["full_archive"], 24000)

    def test_verified_paid_status_recovers_stale_zero_without_resetting_usage(self):
        with patch.dict(os.environ, {"API_FOOTBALL_DAILY_LIMIT": "75000"}):
            quota = DailyQuota(
                self.path, "match_center", {
                    "match_center": 650,
                    "odds": 600,
                    "odds_retry": 1800,
                    "odds_m20": 1200,
                },
            )
            original_usage = {
                "full_archive": 25709, "match_center": 97,
                "odds": 600, "odds_retry": 303,
                "odds_m20": 125,
            }
            self.path.write_text(json.dumps({
                "day": self.today, "remaining": 0,
                "used": original_usage,
            }))
            get_status = Mock(return_value=status(used=27811, limit=75000))
            self.assertEqual(
                baseline_once(quota, get_status),
                ("BASELINED", 47189),
            )
            get_status.assert_called_once()
            state = self.read()
            self.assertEqual(state["used"], original_usage)
            self.assertEqual(state["confirmed_api_limit"], 75000)
            self.assertEqual(state["quota_status_baselined_day"], self.today)
            self.assertEqual(
                baseline_once(quota, get_status)[0],
                "ALREADY_BASELINED",
            )
            get_status.assert_called_once()
            self.assertEqual(quota.charge(500)[1], 47188)

    def test_paid_status_discounts_concurrent_archive_charges(self):
        with patch.dict(os.environ, {"API_FOOTBALL_DAILY_LIMIT": "75000"}):
            quota = DailyQuota(
                self.path, "match_center", {"match_center": 650},
            )
            self.path.write_text(json.dumps({
                "day": self.today, "remaining": 0,
                "used": {"full_archive": 25709, "match_center": 97},
            }))

            def in_flight_status():
                # Represents an archive debit during the external /status
                # request, under the exact same file lock as production.
                with quota.state() as state:
                    state["used"]["full_archive"] += 3
                return status(used=27811, limit=75000)

            self.assertEqual(
                baseline_once(quota, in_flight_status),
                ("BASELINED", 47186),
            )
            self.assertEqual(self.read()["used"]["full_archive"], 25712)

    def test_paid_status_rejects_counter_regression_without_recredit(self):
        with patch.dict(os.environ, {"API_FOOTBALL_DAILY_LIMIT": "75000"}):
            quota = DailyQuota(self.path, "match_center", {"match_center": 650})
            self.path.write_text(json.dumps({
                "day": self.today, "remaining": 0,
                "used": {"full_archive": 25709},
            }))

            def resetting_status():
                with quota.state() as state:
                    state["used"]["full_archive"] = 0
                return status(used=27811, limit=75000)

            self.assertEqual(
                baseline_once(quota, resetting_status),
                ("STATE_CHANGED", None),
            )
            self.assertEqual(self.read()["remaining"], 0)

    def test_paid_status_does_not_rebase_wrong_or_unavailable_entitlement(self):
        with patch.dict(os.environ, {"API_FOOTBALL_DAILY_LIMIT": "75000"}):
            quota = DailyQuota(self.path, "match_center", {"match_center": 650})
            self.path.write_text(json.dumps({
                "day": self.today, "remaining": 0, "used": {},
            }))
            self.assertEqual(
                baseline_once(
                    quota, lambda: status(used=5000, limit=7500),
                )[0],
                "STATUS_FAILED",
            )
            self.assertEqual(self.read()["remaining"], 0)
            self.assertNotIn("confirmed_api_limit", self.read())

    def test_wrong_subscription_limit_keeps_block(self):
        self.seed()
        result, error = reconcile_one(self.quota, lambda: status(limit=100))
        self.assertEqual((result, error), ("STATUS_FAILED", "ValueError"))
        self.assertIn("quota_header_hold", self.read())
        with self.assertRaisesRegex(QuotaPaused, "provider_header_anomaly"):
            self.quota.charge(500)

    def test_http_failure_keeps_block_and_rate_limits_retries(self):
        self.seed()
        fetch = Mock(side_effect=ConnectionError("Unavailable"))
        self.assertEqual(reconcile_one(self.quota, fetch)[0], "STATUS_FAILED")
        self.assertEqual(reconcile_one(self.quota, fetch)[0], "COOLDOWN")
        fetch.assert_called_once()
        self.assertIn("quota_header_hold", self.read())

    def test_provider_low_remaining_never_increases_local_balance(self):
        self.seed()
        self.assertEqual(reconcile_one(self.quota, lambda: status(used=7400)),
                         ("RECOVERED", 100))
        with self.assertRaisesRegex(QuotaPaused, "daily_reserve"):
            self.quota.charge(500)


    def test_daily_baseline_prevents_first_header_anomaly(self):
        self.seed(hold=False)
        fetch = Mock(return_value=status(used=1786))
        self.assertEqual(baseline_once(self.quota, fetch),
                         ("BASELINED", 5714))
        self.assertEqual(baseline_once(self.quota, fetch)[0], "ALREADY_BASELINED")
        fetch.assert_called_once()
        self.assertEqual(self.read()["used"], {"match_center": 1})
        self.assertEqual(self.quota.charge(500)[1], 5713)
        self.quota.observe(self.today, 5713)
        self.assertNotIn("quota_header_hold", self.read())

    def test_daily_baseline_fail_open_but_paid_quota_stays_guarded(self):
        self.seed(hold=False)
        fetch = Mock(side_effect=ConnectionError("offline"))
        self.assertEqual(baseline_once(self.quota, fetch),
                         ("STATUS_FAILED", "ConnectionError"))
        self.assertEqual(baseline_once(self.quota, fetch)[0], "COOLDOWN")
        fetch.assert_called_once()
        self.assertEqual(self.read()["remaining"], 7499)
        self.assertNotIn("quota_header_hold", self.read())

    def test_old_outage_alert_and_recovery_are_single_messages(self):
        self.seed()
        now = datetime.now(timezone.utc)
        incident = (now - timedelta(minutes=20)).isoformat()
        with self.quota.state() as ledger:
            ledger["quota_header_hold"]["observed_at_utc"] = incident
        send = Mock(return_value=True)
        self.assertEqual(alert_outage(self.quota, send, now=now), "ALERT_SENT")
        self.assertEqual(alert_outage(self.quota, send, now=now), "ALREADY_SENT")
        self.assertEqual(send.call_count, 1)
        self.assertEqual(reconcile_one(self.quota, lambda: status(used=1786))[0],
                         "RECOVERED")
        self.assertTrue(self.read()["quota_recovery_notice_pending"])
        self.assertEqual(notify_recovered(self.quota, send, now=now), "RECOVERY_SENT")
        self.assertEqual(notify_recovered(self.quota, send, now=now), "NOT_PENDING")
        self.assertEqual(send.call_count, 2)

    def test_transient_hold_does_not_alert(self):
        self.seed()
        now = datetime.now(timezone.utc)
        with self.quota.state() as ledger:
            ledger["quota_header_hold"]["observed_at_utc"] = (
                now - timedelta(minutes=3)).isoformat()
        send = Mock(return_value=True)
        self.assertEqual(alert_outage(self.quota, send, now=now), "TOO_EARLY")
        send.assert_not_called()

    def test_failed_alert_retries_no_faster_than_cooldown(self):
        self.seed()
        now = datetime.now(timezone.utc)
        with self.quota.state() as ledger:
            ledger["quota_header_hold"]["observed_at_utc"] = (
                now - timedelta(minutes=20)).isoformat()
        send = Mock(return_value=False)
        self.assertEqual(alert_outage(self.quota, send, now=now), "ALERT_FAILED")
        self.assertEqual(alert_outage(self.quota, send, now=now), "COOLDOWN")
        send.assert_called_once()


if __name__ == "__main__":
    unittest.main()
