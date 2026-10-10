from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone as dt_timezone
from types import SimpleNamespace
import json
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.db import close_old_connections
from django.test import TestCase, TransactionTestCase, override_settings
from django.core.management import call_command

from provider_data.models import (
    Provider,
    ProviderEndpoint,
    ProviderQuotaWindow,
    ProviderRequestReservation,
)
from provider_data.services.goal_quota import (
    GoalQuotaCoordinator,
    GoalQuotaDuplicate,
    configure_goal_quota,
)
from provider_data.services.quota import QuotaDenied
from provider_data.adapters.goal_api import GoalApiClient, GoalApiConfigurationError
from provider_data.adapters.goal_api import GoalApiNetworkError, GoalApiResponse
from provider_data.management.commands.collect_goal_api_details import (
    quality_endpoint_is_covered,
)


UTC = dt_timezone.utc


class GoalQuotaFixtureMixin:
    def make_goal(self, *, now=None):
        now = now or datetime(2026, 10, 10, 12, tzinfo=UTC)
        provider = Provider.objects.create(slug="goal_api", name="GOAL API")
        for key, capability, path in (
            ("fixtures", "fixtures", "/fixtures/date/{date}"),
            ("statistics", "team_match_stats", "/fixtures/{match_id}/statistics"),
            ("lineups", "lineups", "/fixtures/{match_id}/lineups"),
            ("events", "events", "/fixtures/{match_id}/events"),
        ):
            ProviderEndpoint.objects.create(
                provider=provider,
                key=key,
                capability=capability,
                path_template=path,
            )
        policy = configure_goal_quota(provider, now=now)
        return provider, policy

    @staticmethod
    def confirm_from(policy, value):
        policy.metadata = {
            **policy.metadata,
            "ledger_complete_from_utc": value.isoformat(),
        }
        policy.save(update_fields=["metadata"])


class GoalQuotaTests(GoalQuotaFixtureMixin, TestCase):
    @override_settings(PROVIDER_DISALLOW_INDEPENDENT_QUOTA=True)
    def test_independent_staging_database_is_forbidden(self):
        provider, _ = self.make_goal()
        with self.assertRaisesRegex(QuotaDenied, "independent_quota_database_forbidden"):
            GoalQuotaCoordinator(provider)

    def test_transport_observes_reservation_before_request(self):
        provider, policy = self.make_goal()
        self.confirm_from(policy, datetime(2020, 1, 1, tzinfo=UTC))

        class MockTransport:
            def get(inner_self, path, params=None, *, quota_reservation_id=None):
                reservation = ProviderRequestReservation.objects.get(
                    pk=quota_reservation_id,
                )
                self.assertEqual(reservation.status, "reserved")
                return GoalApiResponse(
                    status_code=200,
                    payload={"success": True, "data": [{"id": "x"}]},
                    raw_body=b'{"success":true}',
                    headers={"x-ratelimit-remaining": "998"},
                    path=path,
                    params=params or {},
                )

        response, receipt = GoalQuotaCoordinator(provider).get(
            MockTransport(),
            "/fixtures/a/statistics",
            source="legacy",
            metadata={"test": True},
        )
        self.assertEqual(response.status_code, 200)
        receipt.reservation.refresh_from_db()
        self.assertEqual(receipt.reservation.status, "succeeded")
        self.assertEqual(receipt.reservation.metric.http_status, 200)

    def test_network_uncertain_attempt_remains_charged(self):
        provider, policy = self.make_goal()
        self.confirm_from(policy, datetime(2020, 1, 1, tzinfo=UTC))

        class FailingTransport:
            def get(inner_self, path, params=None, *, quota_reservation_id=None):
                self.assertTrue(quota_reservation_id)
                raise GoalApiNetworkError("uncertain")

        with self.assertRaises(GoalApiNetworkError):
            GoalQuotaCoordinator(provider).get(
                FailingTransport(),
                "/fixtures/a/statistics",
                source="legacy",
            )
        reservation = ProviderRequestReservation.objects.get()
        self.assertEqual(reservation.status, "failed")
        self.assertEqual(ProviderQuotaWindow.objects.get().used_units, 1)

    def test_direct_legacy_transport_is_blocked_before_http(self):
        client = GoalApiClient(api_key="test-only")
        with patch("provider_data.adapters.goal_api.urlopen") as transport:
            with self.assertRaisesRegex(GoalApiConfigurationError, "reserve shared quota"):
                client.get("/leagues")
        transport.assert_not_called()

    def test_999_of_1000_prevents_a_new_batch(self):
        now = datetime(2026, 10, 11, 12, tzinfo=UTC)
        provider, policy = self.make_goal()
        coordinator = GoalQuotaCoordinator(provider)
        first = coordinator.reserve(
            "/fixtures/date/2026-10-10",
            params={"limit": 100, "offset": 0},
            source="legacy",
            now=now,
        )
        window = ProviderQuotaWindow.objects.get(policy=policy)
        window.used_units = 999
        window.observed_remaining = None
        window.save(update_fields=["used_units", "observed_remaining"])
        decision = coordinator.inspect(
            "/fixtures/date/2026-10-10", lane="historical", now=now,
        )
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reason, "exhausted")
        self.assertEqual(ProviderRequestReservation.objects.count(), 1)
        self.assertIsNotNone(first.reservation.pk)

    def test_restart_uses_persisted_shared_ledger(self):
        now = datetime(2026, 10, 11, 12, tzinfo=UTC)
        provider, _ = self.make_goal()
        GoalQuotaCoordinator(provider).reserve(
            "/fixtures/a/statistics", source="legacy", now=now,
        )
        restarted = GoalQuotaCoordinator(Provider.objects.get(pk=provider.pk))
        restarted.reserve("/fixtures/b/statistics", source="research", now=now)
        window = ProviderQuotaWindow.objects.get()
        self.assertEqual(window.used_units, 2)
        self.assertEqual(
            set(ProviderRequestReservation.objects.values_list("metadata__collector", flat=True)),
            {"legacy", "research"},
        )

    def test_utc_reset_waits_for_complete_ledger_cutoff(self):
        provider, _ = self.make_goal(now=datetime(2026, 10, 10, 12, tzinfo=UTC))
        coordinator = GoalQuotaCoordinator(provider)
        with self.assertRaisesRegex(QuotaDenied, "goal_quota_remaining_unknown"):
            coordinator.reserve(
                "/fixtures/a/statistics",
                source="legacy",
                now=datetime(2026, 10, 10, 23, 59, tzinfo=UTC),
            )
        receipt = coordinator.reserve(
            "/fixtures/a/statistics",
            source="legacy",
            now=datetime(2026, 10, 11, 0, 0, tzinfo=UTC),
        )
        self.assertIsNotNone(receipt.reservation.pk)

    def test_429_cooldown_survives_utc_reset(self):
        before = datetime(2026, 10, 10, 23, 59, 30, tzinfo=UTC)
        provider, policy = self.make_goal()
        self.confirm_from(policy, datetime(2026, 10, 10, tzinfo=UTC))
        coordinator = GoalQuotaCoordinator(provider)
        receipt = coordinator.reserve(
            "/fixtures/a/statistics", source="legacy", now=before,
        )
        coordinator.manager.record_response(
            receipt.reservation,
            http_status=429,
            semantic_status="rate_limited",
            response_headers={"Retry-After": "120"},
            now=before,
        )
        decision = coordinator.inspect(
            "/fixtures/b/statistics",
            lane="historical",
            now=before + timedelta(seconds=60),
        )
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reason, "cooldown")

    def test_duplicate_request_does_not_debit_twice(self):
        now = datetime(2026, 10, 11, 12, tzinfo=UTC)
        provider, _ = self.make_goal()
        coordinator = GoalQuotaCoordinator(provider)
        coordinator.reserve(
            "/fixtures/a/lineups", source="legacy", now=now,
        )
        with self.assertRaises(GoalQuotaDuplicate):
            coordinator.reserve(
                "/fixtures/a/lineups", source="research", now=now,
            )
        self.assertEqual(ProviderQuotaWindow.objects.get().used_units, 1)

    def test_quality_covered_endpoints_are_skipped_before_reservation(self):
        link = SimpleNamespace(
            api_stats_usable=True,
            complete_lineup_available=True,
        )
        self.assertTrue(quality_endpoint_is_covered(link, "statistics"))
        self.assertTrue(quality_endpoint_is_covered(link, "lineups"))
        self.assertFalse(quality_endpoint_is_covered(link, "events"))
        self.assertEqual(ProviderRequestReservation.objects.count(), 0)

    def test_research_ledger_import_is_idempotent(self):
        provider, policy = self.make_goal()
        records = []
        for index, status in enumerate((200, 429)):
            records.append({
                "provider": "goal_api",
                "fetched_at": f"2026-10-09T20:4{index}:00Z",
                "endpoint": f"/fixtures/import-{index}/statistics",
                "params": {},
                "http_status": status,
                "payload_size_bytes": 10,
                "response_headers": (
                    {"retry-after": "120"}
                    if status == 429
                    else {"x-ratelimit-remaining": "999"}
                ),
                "raw_path": f"/archive/{index}.json",
                "content_sha256": str(index) * 64,
            })
        with tempfile.TemporaryDirectory() as directory:
            ledger = Path(directory) / "request_ledger.ndjson"
            ledger.write_text(
                "".join(json.dumps(row) + "\n" for row in records),
                encoding="utf-8",
            )
            for _ in range(2):
                call_command(
                    "import_goal_research_quota_ledger",
                    str(ledger),
                    date="2026-10-09",
                    expected_count=2,
                    commit=True,
                    verbosity=0,
                )
        window = ProviderQuotaWindow.objects.get(
            policy=policy,
            window_start=datetime(2026, 10, 9, tzinfo=UTC),
        )
        self.assertEqual(window.used_units, 2)
        self.assertEqual(ProviderRequestReservation.objects.count(), 2)


class GoalQuotaConcurrencyTests(GoalQuotaFixtureMixin, TransactionTestCase):
    reset_sequences = True

    def test_parallel_collectors_stop_at_shared_limit(self):
        now = datetime(2026, 10, 11, 12, tzinfo=UTC)
        provider, policy = self.make_goal()
        coordinator = GoalQuotaCoordinator(provider)
        coordinator.reserve("/fixtures/seed/statistics", source="seed", now=now)
        window = ProviderQuotaWindow.objects.get(policy=policy)
        window.used_units = 990
        window.save(update_fields=["used_units"])

        def worker(index):
            close_old_connections()
            try:
                local_provider = Provider.objects.get(pk=provider.pk)
                GoalQuotaCoordinator(local_provider).reserve(
                    f"/fixtures/{index}/statistics",
                    source="parallel",
                    now=now,
                )
                return True
            except QuotaDenied:
                return False
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=12) as pool:
            results = list(pool.map(worker, range(24)))
        self.assertEqual(sum(results), 9)
        self.assertEqual(ProviderQuotaWindow.objects.get(policy=policy).used_units, 999)
