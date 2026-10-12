from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase

from football.models import ExternalMatchId, ExternalProvider, Match, Season, Team, Tournament
from predictions.management.commands.capture_magicscore_odds_targets import (
    CaptureBudgetPaused,
    fetch_complete_receipt,
    persist_target_receipt,
    target_can_start,
    validate_execution_quota,
)
from predictions.services.odds_foundation.domain import Cutoff
from predictions.services.odds_foundation.operations_v1_2 import (
    classify_daily_health,
    dataset_manifest,
    model_dataset_rows,
    same_cohort_delta,
)
from predictions.services.odds_foundation.repository import InMemoryOddsRepository
from predictions.test_odds_expansion_v1_1 import KICKOFF, core_quotes


class ExecutionSafetyTests(SimpleTestCase):
    def test_real_execution_guard_rejects_non_api_provider(self):
        with self.assertRaises(CommandError):
            call_command("capture_magicscore_odds_targets", "--execute", "--provider", "beton")

    def test_quota_validation_requires_current_persistent_ledger(self):
        plan = {"planned_requests": 1, "quota": {
            "ledger_valid": False, "ledger_path": None,
        }}
        with self.assertRaises(CommandError):
            validate_execution_quota(plan, 1, date(2026, 9, 29))

    def test_quota_reserve_and_consumer_budget_are_enforced(self):
        quota = {
            "ledger_valid": True, "ledger_path": "/tmp/ledger",
            "ledger_day": "2026-09-29", "consumer": "odds_retry",
            "consumer_remaining": 10, "quota_remaining": 505,
            "emergency_recovery_reserve": 500,
        }
        with self.assertRaises(CommandError):
            validate_execution_quota({"planned_requests": 6, "quota": quota}, 6, date(2026, 9, 29))

    def test_close_start_guard_skips_race_to_boundary(self):
        target = {"cutoff": "CLOSE", "closes_at": KICKOFF.isoformat()}
        self.assertFalse(target_can_start(target, KICKOFF - timedelta(seconds=29)))
        self.assertTrue(target_can_start(target, KICKOFF - timedelta(seconds=30)))

    def test_non_close_target_must_still_begin_before_boundary(self):
        target = {"cutoff": "T1", "closes_at": KICKOFF.isoformat()}
        self.assertTrue(target_can_start(target, KICKOFF))
        self.assertFalse(target_can_start(target, KICKOFF + timedelta(microseconds=1)))

    def test_partial_pagination_can_retry_from_page_one(self):
        class Client:
            def __init__(self):
                self.request_count = 0
                self.abort = True

            def get(self, endpoint, params, use_cache, before_request):
                before_request()
                self.request_count += 1
                number = int(params.get("page", 1))
                return {"paging": {"current": number, "total": 2}, "response": [{"page": number}]}

        client = Client()

        def first_guard():
            if client.request_count == 1:
                raise CaptureBudgetPaused("boundary")

        with self.assertRaises(CaptureBudgetPaused):
            fetch_complete_receipt(client, "1", first_guard)
        client.request_count = 0
        raw, rows = fetch_complete_receipt(client, "1", lambda: None)
        self.assertEqual([row["page"] for row in rows], [1, 2])
        self.assertEqual(raw["pagination"]["pages_captured"], 2)


def coverage_payload(total=10, core=5):
    metric = lambda count: {"count": count, "percentage": count * 10.0}
    cutoff = {
        "total_fixtures": total,
        "any_source": metric(8),
        "markets": {
            "MATCH_WINNER_1X2": metric(core),
            "TOTAL_GOALS_25": metric(core),
            "BTTS": metric(core),
        },
        "combinations": {"CORE_3": metric(core)},
    }
    return {
        "date": "2026-09-29", "days": 1,
        "cutoffs": {cutoff_name.value: cutoff for cutoff_name in Cutoff},
    }


class RolloutTelemetryTests(SimpleTestCase):
    def test_same_cohort_comparison_reports_exact_delta(self):
        before = coverage_payload(core=5)
        after = coverage_payload(core=7)
        delta = same_cohort_delta(before, after)
        self.assertEqual(delta["cohort_drift"], 0)
        self.assertEqual(delta["by_cutoff"]["T1"]["CORE_3"]["delta"], 2)

    def test_same_cohort_comparison_rejects_drift(self):
        before = coverage_payload(total=10)
        after = coverage_payload(total=11)
        with self.assertRaises(ValueError):
            same_cohort_delta(before, after)

    def test_daily_slo_classifies_healthy_degraded_and_critical(self):
        collector = {"partial_pagination": 0, "provider_errors": 0,
                     "provider_available": True, "target_success_rate": 1.0}
        quota = {"remaining": 1000, "reserve": 500}
        healthy = {"ANY_PROVIDER_EVENT": 95, "T24": 70, "T6": 90, "T1": 80, "CLOSE": 65}
        self.assertEqual(classify_daily_health(coverage=healthy, quota=quota, collector=collector)["status"], "HEALTHY")
        degraded = dict(healthy, CLOSE=20)
        self.assertEqual(classify_daily_health(coverage=degraded, quota=quota, collector=collector)["status"], "DEGRADED")
        critical_collector = dict(collector, partial_pagination=1)
        self.assertEqual(classify_daily_health(coverage=healthy, quota=quota, collector=critical_collector)["status"], "CRITICAL")

    def test_model_dataset_export_is_deterministic_and_offline(self):
        fixtures = [SimpleNamespace(id=1, start_timestamp=KICKOFF)]
        repository = InMemoryOddsRepository(core_quotes())
        first = model_dataset_rows(fixtures, repository)
        second = model_dataset_rows(fixtures, repository)
        self.assertEqual(first, second)
        self.assertEqual(dataset_manifest(first), dataset_manifest(second))
        self.assertFalse(dataset_manifest(first)["network_required"])
        self.assertTrue(first)
        self.assertEqual(first[0]["fixture_id"], 1)


class ReceiptPersistenceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        home = Team.objects.create(name="Home")
        away = Team.objects.create(name="Away")
        tournament = Tournament.objects.create(name="League")
        season = Season.objects.create(tournament=tournament, name="2026")
        cls.match = Match.objects.create(
            home_team=home, away_team=away, tournament=tournament, season=season,
            start_timestamp=KICKOFF,
        )
        ExternalMatchId.objects.create(
            match=cls.match, provider=ExternalProvider.API_FOOTBALL, external_id="123",
        )

    def test_first_available_receipt_wins_duplicate_retry(self):
        target = {"fixture_id": self.match.id, "provider_fixture_id": "123", "cutoff": "CLOSE"}
        captured = KICKOFF - timedelta(minutes=30)
        raw = {"response": []}
        first, changed = persist_target_receipt(
            target=target, raw_data=raw, rows=[], captured_at=captured,
        )
        self.assertTrue(changed)
        first.available = True
        first.save(update_fields=("available",))
        second, changed = persist_target_receipt(
            target=target, raw_data={"response": [{"fixture": {"id": 123}}]},
            rows=[{"fixture": {"id": 123}}], captured_at=captured + timedelta(seconds=1),
        )
        self.assertFalse(changed)
        self.assertEqual(first.pk, second.pk)
