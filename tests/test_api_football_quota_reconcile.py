"""Offline recovery tests: no provider HTTP, DB access, or shared production ledger."""
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock

from data_collector.api_football.quota import DailyQuota, QuotaPaused
from scripts.api_football_quota_reconcile import (
    reconcile_one, baseline_once, alert_outage, notify_recovered,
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
