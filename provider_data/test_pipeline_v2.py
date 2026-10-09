from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from unittest.mock import patch

from django.db import close_old_connections
from django.test import TestCase, TransactionTestCase
from django.utils import timezone

from football.models import Match, MatchStatistics, RawMatchData, Season, Team, Tournament

from provider_data.adapters.registry import load_builtin_adapters
from provider_data.adapters.base import AdapterResponse, EndpointDefinition, ProviderAdapter
from provider_data.adapters.registry import AdapterRegistry
from provider_data.models import (
    CollectionLane,
    Provider,
    ProviderCollectionTask,
    ProviderEndpoint,
    ProviderCapability,
    ProviderMatchEventObservation,
    ProviderMatchLink,
    ProviderMatchStatisticsObservation,
    ProviderNormalizationAttempt,
    ProviderQuotaPolicy,
    ProviderQuotaWindow,
    ProviderRequestMetric,
    ProviderRequestReservation,
    ProviderRawSnapshot,
    ProviderProductProjection,
    QuotaWindowKind,
    SemanticStatus,
    ReservationStatus,
)
from provider_data.services.quota import QuotaDenied, QuotaManager
from provider_data.services.scheduler import AdaptiveCollectionScheduler
from provider_data.services.replay import RawReplayService
from provider_data.services.match_stats_router import MatchStatisticsRouter
from provider_data.services.product_projection import ProductProjectionService
from provider_data.services.executor import ProviderTaskExecutor
from provider_data.services.observability import provider_pipeline_report
from provider_data.services.coverage_audit import audit_replay_coverage
from provider_data.quality import events_are_usable, lineup_quality, statistics_quality
from predictions.services.product_sync import build_product_payload, build_provider_history_payload


class PipelineFixtureMixin:
    def make_endpoint(self, slug="test_provider", cost=1):
        provider = Provider.objects.create(slug=slug, name=slug)
        endpoint = ProviderEndpoint.objects.create(
            provider=provider,
            key="statistics",
            capability="team_match_stats",
            path_template="/statistics/{match_id}",
            quota_cost=cost,
        )
        return provider, endpoint

    def policy(self, provider, **kwargs):
        values = {
            "name": kwargs.pop("name", "daily"),
            "window_kind": kwargs.pop("window_kind", QuotaWindowKind.CALENDAR_DAY),
            "limit_units": kwargs.pop("limit_units", 100),
            "timezone_name": "Europe/Kyiv",
        }
        values.update(kwargs)
        return ProviderQuotaPolicy.objects.create(provider=provider, **values)


class AdapterContractTests(TestCase):
    def test_initial_provider_adapters_are_registered(self):
        registry = load_builtin_adapters()
        self.assertEqual(
            registry.slugs(),
            ("api_football", "bsd_football", "goal_api", "highlightly"),
        )
        for slug in ("api_football", "bsd_football", "goal_api"):
            adapter_type = registry._types[slug]
            keys = {row.key for row in adapter_type.endpoints}
            self.assertIn("fixtures", keys)
            self.assertIn("statistics", keys)
            self.assertIn("lineups", keys)
        highlightly = registry._types["highlightly"]
        self.assertTrue(all(not endpoint.operational for endpoint in highlightly.endpoints))


class QualityPredicateTests(TestCase):
    def test_statistics_require_real_pairs_and_accept_zero(self):
        stats = {
            "home_shots": 0, "away_shots": 0,
            "home_corners": 1, "away_corners": 2,
            "home_fouls": 3, "away_fouls": 4,
            "home_offsides": 0, "away_offsides": 1,
            "home_possession": 50, "away_possession": 50,
            "home_red_cards": 0,
            "metadata": {"many": "keys do not count"},
        }
        quality = statistics_quality(stats)
        self.assertEqual(quality["available_pair_count"], 5)
        self.assertTrue(quality["is_usable"])
        self.assertNotIn("red_cards", quality["paired_fields"])

    def test_statistics_conflict_removes_pair_from_usable_count(self):
        stats = {
            f"{side}_{name}": 0
            for name in ("shots", "corners", "fouls", "offsides", "possession")
            for side in ("home", "away")
        }
        quality = statistics_quality(stats, conflicts={"shots": [1, 2]})
        self.assertEqual(quality["available_pair_count"], 5)
        self.assertEqual(quality["usable_pair_count"], 4)
        self.assertFalse(quality["is_usable"])


    def test_statistics_usable_is_not_necessarily_complete(self):
        def paired(names):
            return {
                f"{side}_{name}": 0
                for name in names
                for side in ("home", "away")
            }

        partial = statistics_quality(paired([
            "shots", "corners", "fouls",
            "offsides", "possession",
        ]))
        self.assertTrue(partial["is_usable"])
        self.assertFalse(partial["is_complete"])
        self.assertEqual(
            partial["missing_core_groups"], ["shots_on_target"]
        )

        bsd = statistics_quality(paired([
            "total_shots", "shots_on_target",
            "ball_possession", "corner_kicks", "fouls",
        ]))
        self.assertTrue(bsd["is_usable"])
        self.assertTrue(bsd["is_complete"])

        goal = statistics_quality(paired([
            "shots", "shots_on_goal",
            "possession", "corners", "fouls",
        ]))
        self.assertTrue(goal["is_complete"])

        conflicted = statistics_quality(
            paired([
                "total_shots", "shots_on_target",
                "ball_possession", "corner_kicks", "fouls",
            ]),
            conflicts={"fouls": [1, 2]},
        )
        self.assertFalse(conflicted["is_complete"])

    def test_lineup_requires_unique_starters_on_both_sides(self):
        players = []
        for side in ("home", "away"):
            players.extend({
                "side": side, "starter": True,
                "external_player_id": str(index), "player_name": f"P{index}",
            } for index in range(11))
        players.append(dict(players[0]))
        self.assertTrue(lineup_quality(players)["is_complete"])
        players[-1] = dict(players[11])
        players.pop(12)
        self.assertFalse(lineup_quality(players)["is_complete"])

    def test_empty_and_unknown_events_are_not_usable(self):
        self.assertFalse(events_are_usable([]))
        self.assertFalse(events_are_usable([{"event_type": "unknown"}]))
        self.assertTrue(events_are_usable([{"event_type": "goal", "minute": 0}]))


class QuotaManagerTests(PipelineFixtureMixin, TestCase):
    def setUp(self):
        self.provider, self.endpoint = self.make_endpoint()
        self.manager = QuotaManager()

    def reserve(self, key, **kwargs):
        return self.manager.reserve(
            self.endpoint,
            lane=CollectionLane.PREMATCH,
            idempotency_key=key,
            **kwargs,
        )

    def test_unknown_quota_is_closed(self):
        with self.assertRaisesRegex(QuotaDenied, "unknown_quota"):
            self.reserve("unknown")

    def test_idempotency_does_not_double_debit(self):
        self.policy(self.provider)
        first = self.reserve("same")
        second = self.reserve("same")
        self.assertTrue(first.created)
        self.assertFalse(second.created)
        self.assertEqual(first.reservation.pk, second.reservation.pk)
        self.assertEqual(ProviderQuotaWindow.objects.get().used_units, 1)

    def test_configured_plan_can_drop_7500_to_100_then_raise(self):
        policy = self.policy(self.provider, limit_units=7500)
        self.reserve("first")
        window = ProviderQuotaWindow.objects.get()
        window.used_units = 100
        window.save(update_fields=["used_units"])
        policy.limit_units = 100
        policy.save(update_fields=["limit_units"])
        with self.assertRaisesRegex(QuotaDenied, "exhausted"):
            self.reserve("lowered")
        policy.limit_units = 7500
        policy.save(update_fields=["limit_units"])
        self.assertTrue(self.reserve("raised").created)

    def test_unlimited_day_does_not_disable_minute_cap(self):
        self.policy(
            self.provider,
            name="daily-unlimited",
            is_unlimited=True,
            limit_units=None,
        )
        self.policy(
            self.provider,
            name="minute",
            window_kind=QuotaWindowKind.CALENDAR_MINUTE,
            limit_units=1,
        )
        self.reserve("one")
        with self.assertRaisesRegex(QuotaDenied, "exhausted"):
            self.reserve("two")

    def test_trusted_remaining_header_only_lowers_active_budget(self):
        policy = self.policy(
            self.provider,
            limit_units=7500,
            trust_headers=True,
            header_mapping={"remaining": "x-ratelimit-remaining"},
        )
        result = self.reserve("header")
        self.manager.record_response(
            result.reservation,
            http_status=200,
            semantic_status=SemanticStatus.SUCCESS,
            response_headers={"X-RateLimit-Remaining": "0"},
        )
        with self.assertRaisesRegex(QuotaDenied, "exhausted"):
            self.reserve("after-header")
        policy.refresh_from_db()
        self.assertEqual(policy.limit_units, 7500)

    def test_429_retry_after_starts_cooldown_without_refund(self):
        self.policy(self.provider, limit_units=10)
        result = self.reserve("rate-limit")
        self.manager.record_response(
            result.reservation,
            http_status=429,
            semantic_status=SemanticStatus.RATE_LIMITED,
            response_headers={"Retry-After": "120"},
        )
        with self.assertRaisesRegex(QuotaDenied, "cooldown"):
            self.reserve("during-cooldown")
        self.assertEqual(ProviderQuotaWindow.objects.get().used_units, 1)

    def test_noncritical_cannot_consume_critical_reserve(self):
        self.policy(self.provider, limit_units=2, reserve_units=1)
        self.reserve("normal")
        with self.assertRaisesRegex(QuotaDenied, "exhausted"):
            self.reserve("normal-2")
        result = self.reserve("critical", is_critical=True)
        self.assertTrue(result.created)

    def test_rolling_window_is_enforced_independently(self):
        self.policy(
            self.provider,
            name="rolling-60",
            window_kind=QuotaWindowKind.ROLLING,
            window_seconds=60,
            limit_units=2,
        )
        self.reserve("rolling-1")
        self.reserve("rolling-2")
        with self.assertRaisesRegex(QuotaDenied, "exhausted"):
            self.reserve("rolling-3")

    def test_response_metrics_drop_unapproved_headers(self):
        self.policy(self.provider, limit_units=10)
        result = self.reserve("safe-headers")
        self.manager.record_response(
            result.reservation,
            http_status=500,
            semantic_status=SemanticStatus.ERROR,
            response_headers={
                "Authorization": "must-not-persist",
                "X-RateLimit-Remaining": "9",
            },
        )
        headers = result.reservation.__class__.objects.get(
            pk=result.reservation.pk
        ).metric.response_headers
        self.assertNotIn("authorization", headers)
        self.assertEqual(headers["x-ratelimit-remaining"], "9")


class SchedulerTests(PipelineFixtureMixin, TestCase):
    def test_dry_run_is_prioritized_and_has_no_side_effects(self):
        provider, endpoint = self.make_endpoint()
        self.policy(provider, limit_units=10)
        now = timezone.now()
        historical = ProviderCollectionTask.objects.create(
            provider=provider,
            endpoint=endpoint,
            capability="team_match_stats",
            lane=CollectionLane.HISTORICAL,
            dedupe_key="history:1",
            due_at=now - timedelta(days=1),
            expected_gain=1.0,
        )
        live = ProviderCollectionTask.objects.create(
            provider=provider,
            endpoint=endpoint,
            capability="team_match_stats",
            lane=CollectionLane.LIVE,
            dedupe_key="live:1",
            due_at=now - timedelta(minutes=1),
            expected_gain=0.1,
        )
        rows = AdaptiveCollectionScheduler().plan(now=now)
        self.assertEqual([row.task_id for row in rows], [live.pk, historical.pk])
        self.assertTrue(all(row.allowed for row in rows))
        self.assertEqual(ProviderRequestReservation.objects.count(), 0)
        self.assertEqual(ProviderQuotaWindow.objects.count(), 0)


class ConcurrentQuotaTests(PipelineFixtureMixin, TransactionTestCase):
    reset_sequences = True

    def test_concurrent_workers_cannot_exceed_limit(self):
        provider, endpoint = self.make_endpoint()
        self.policy(provider, limit_units=7)

        def worker(index):
            close_old_connections()
            try:
                QuotaManager().reserve(
                    ProviderEndpoint.objects.get(pk=endpoint.pk),
                    lane=CollectionLane.LIVE,
                    idempotency_key=f"worker:{index}",
                )
                return True
            except QuotaDenied:
                return False
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=12) as pool:
            results = list(pool.map(worker, range(24)))
        self.assertEqual(sum(results), 7)
        self.assertEqual(ProviderRequestReservation.objects.count(), 7)
        self.assertEqual(ProviderQuotaWindow.objects.get().used_units, 7)


class ExecutorTests(PipelineFixtureMixin, TestCase):
    def executor_fixture(self, adapter_type=None):
        provider, endpoint = self.make_endpoint(slug="failure_provider")
        self.policy(provider, limit_units=10)
        task = ProviderCollectionTask.objects.create(
            provider=provider,
            endpoint=endpoint,
            capability="team_match_stats",
            lane=CollectionLane.LIVE,
            dedupe_key="failure:1",
            request_params={"path_values": {"match_id": "1"}},
        )
        registry = AdapterRegistry()
        if adapter_type is not None:
            registry.register(adapter_type)
        return task, registry

    def test_opt_in_executor_reserves_then_persists_raw(self):
        provider, endpoint = self.make_endpoint(slug="fake_provider")
        self.policy(provider, limit_units=2)
        task = ProviderCollectionTask.objects.create(
            provider=provider,
            endpoint=endpoint,
            capability="team_match_stats",
            lane=CollectionLane.LIVE,
            dedupe_key="fake:match:1",
            request_params={"path_values": {"match_id": "1"}},
            checkpoint={"identity": {"external_match_id": "1"}},
        )

        class FakeAdapter(ProviderAdapter):
            slug = "fake_provider"
            endpoints = (
                EndpointDefinition(
                    "statistics", "team_match_stats", "/statistics/{match_id}"
                ),
            )

            def execute(self, request):
                return AdapterResponse(
                    200, {"stats": True}, b'{"stats":true}', {}, "success"
                )

        registry = AdapterRegistry()
        registry.register(FakeAdapter)
        _, reservation, snapshot = ProviderTaskExecutor(registry=registry).execute(
            task.pk,
            worker_id="test-worker",
        )
        task.refresh_from_db()
        self.assertEqual(task.status, "complete")
        self.assertEqual(reservation.status, "succeeded")
        self.assertEqual(snapshot.external_match_id, "1")
        self.assertEqual(snapshot.metadata["reservation_id"], reservation.pk)
        self.assertEqual(ProviderQuotaWindow.objects.get().used_units, 1)

        report = provider_pipeline_report()
        provider_report = next(
            item for item in report["providers"] if item["provider"] == "fake_provider"
        )
        self.assertEqual(provider_report["requests"]["requests"], 1)
        self.assertEqual(provider_report["requests"]["successes"], 1)
        self.assertEqual(provider_report["coverage"][0]["receipts"], 1)

    def test_adapter_creation_failure_has_no_reservation_or_lease(self):
        task, registry = self.executor_fixture()
        with self.assertRaisesRegex(KeyError, "No adapter"):
            ProviderTaskExecutor(registry=registry).execute(task.pk, worker_id="worker")
        task.refresh_from_db()
        self.assertEqual((task.status, task.attempts), ("retry", 1))
        self.assertEqual(task.lease_owner, "")
        self.assertIsNone(task.lease_until)
        self.assertEqual(ProviderRequestReservation.objects.count(), 0)
        self.assertEqual(ProviderQuotaWindow.objects.count(), 0)

    def test_prepare_failure_has_no_reservation_or_lease(self):
        class PrepareFailure(ProviderAdapter):
            slug = "failure_provider"
            endpoints = (EndpointDefinition(
                "statistics", "team_match_stats", "/statistics/{match_id}",
            ),)

            def prepare(self, *args, **kwargs):
                raise ValueError("prepare exploded")

            def execute(self, request):
                raise AssertionError("transport must not run")

        task, registry = self.executor_fixture(PrepareFailure)
        with self.assertRaisesRegex(ValueError, "prepare exploded"):
            ProviderTaskExecutor(registry=registry).execute(task.pk, worker_id="worker")
        task.refresh_from_db()
        self.assertEqual(task.status, "retry")
        self.assertEqual(ProviderRequestReservation.objects.count(), 0)
        self.assertEqual(ProviderQuotaWindow.objects.count(), 0)

    def test_transport_failure_is_accounted_and_releases_lease(self):
        class TransportFailure(ProviderAdapter):
            slug = "failure_provider"
            endpoints = (EndpointDefinition(
                "statistics", "team_match_stats", "/statistics/{match_id}",
            ),)

            def execute(self, request):
                raise TimeoutError("transport timeout")

        task, registry = self.executor_fixture(TransportFailure)
        with self.assertRaises(TimeoutError):
            ProviderTaskExecutor(registry=registry).execute(task.pk, worker_id="worker")
        task.refresh_from_db()
        reservation = ProviderRequestReservation.objects.get()
        self.assertEqual(reservation.status, ReservationStatus.FAILED)
        self.assertEqual(reservation.metric.semantic_status, SemanticStatus.ERROR)
        self.assertEqual(task.status, "retry")
        self.assertEqual(task.lease_owner, "")
        self.assertIsNone(task.lease_until)

    def test_raw_failure_keeps_sent_request_metric_and_releases_lease(self):
        class SuccessAdapter(ProviderAdapter):
            slug = "failure_provider"
            endpoints = (EndpointDefinition(
                "statistics", "team_match_stats", "/statistics/{match_id}",
            ),)

            def execute(self, request):
                return AdapterResponse(200, {"ok": True}, b'{"ok":true}', {}, "success")

        task, registry = self.executor_fixture(SuccessAdapter)
        executor = ProviderTaskExecutor(registry=registry)
        with patch.object(executor, "_persist_snapshot", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(OSError, "disk full"):
                executor.execute(task.pk, worker_id="worker")
        task.refresh_from_db()
        reservation = ProviderRequestReservation.objects.get()
        self.assertEqual(reservation.status, ReservationStatus.SUCCEEDED)
        self.assertEqual(ProviderRequestMetric.objects.count(), 1)
        self.assertEqual(ProviderRawSnapshot.objects.count(), 0)
        self.assertEqual(task.status, "blocked")
        self.assertIn("raw_persistence_after_http", task.last_error)
        self.assertIsNone(task.lease_until)

    def test_response_accounting_failure_uses_minimal_recovery(self):
        class SuccessAdapter(ProviderAdapter):
            slug = "failure_provider"
            endpoints = (EndpointDefinition(
                "statistics", "team_match_stats", "/statistics/{match_id}",
            ),)

            def execute(self, request):
                return AdapterResponse(200, {"ok": True}, b'{"ok":true}', {}, "success")

        task, registry = self.executor_fixture(SuccessAdapter)
        with patch.object(QuotaManager, "record_response", side_effect=RuntimeError("metric write")):
            ProviderTaskExecutor(registry=registry).execute(task.pk, worker_id="worker")
        reservation = ProviderRequestReservation.objects.get()
        task.refresh_from_db()
        self.assertEqual(reservation.status, ReservationStatus.SUCCEEDED)
        self.assertEqual(reservation.metadata["accounting_recovery"], "RuntimeError")
        self.assertEqual(ProviderRequestMetric.objects.count(), 1)
        self.assertEqual(task.status, "complete")
        self.assertIsNone(task.lease_until)


class ReplayAndRoutingTests(TestCase):
    def setUp(self):
        home = Team.objects.create(name="Home")
        away = Team.objects.create(name="Away")
        tournament = Tournament.objects.create(name="League")
        season = Season.objects.create(tournament=tournament, name="2026")
        self.match = Match.objects.create(
            home_team=home,
            away_team=away,
            tournament=tournament,
            season=season,
            start_timestamp=timezone.now(),
        )
        self.provider = Provider.objects.create(slug="bsd_football", name="BSD")
        self.link = ProviderMatchLink.objects.create(
            provider=self.provider,
            match=self.match,
            external_match_id="bsd-1",
            is_safe=True,
            is_verified=True,
        )

    def snapshot(self, capability, payload, external_id="bsd-1"):
        return ProviderRawSnapshot.objects.create(
            provider=self.provider,
            capability=capability,
            external_match_id=external_id,
            payload=payload,
            semantic_status="success",
        )


    def test_coverage_identity_requires_exact_snapshot_and_external_id(self):
        from provider_data.services.coverage_audit import (
            _normalized_layer_counts,
            _normalized_source_sets,
        )

        # bsd-1 is already safe and verified in setUp().
        # bsd-2 belongs to the same canonical match but is unverified.
        second_link = ProviderMatchLink.objects.create(
            provider=self.provider,
            match=self.match,
            external_match_id="bsd-2",
            is_safe=False,
            is_verified=False,
        )

        snapshot = self.snapshot(
            "team_match_stats",
            {"response": []},
            external_id="bsd-2",
        )

        observation = ProviderMatchStatisticsObservation.objects.create(
            snapshot=snapshot,
            provider=self.provider,
            match=self.match,
            external_match_id="bsd-2",
            normalization_version="identity_gate_test_v1",
            stats={
                "home_shots": 0, "away_shots": 0,
                "home_corners": 1, "away_corners": 2,
                "home_fouls": 3, "away_fouls": 4,
                "home_offsides": 0, "away_offsides": 1,
                "home_possession": 50, "away_possession": 50,
            },
        )

        def coverage():
            sources = _normalized_source_sets("team_match_stats")
            return _normalized_layer_counts(
                "team_match_stats", sources
            )["bsd_football"]

        # A verified bsd-1 must not validate bsd-2.
        result = coverage()
        self.assertEqual(result["observed"], 1)
        self.assertEqual(result["usable"], 1)
        self.assertEqual(result["safe"], 0)
        self.assertEqual(result["verified"], 0)
        self.assertEqual(result["production_admitted"], 0)

        # The exact matching link must pass.
        second_link.is_safe = True
        second_link.is_verified = True
        second_link.save(update_fields=["is_safe", "is_verified"])

        result = coverage()
        self.assertEqual(result["safe"], 1)
        self.assertEqual(result["verified"], 1)

        # Even a verified link cannot validate a mismatched snapshot.
        observation.external_match_id = "bsd-1"
        observation.save(update_fields=["external_match_id"])

        result = coverage()
        self.assertEqual(result["safe"], 0)
        self.assertEqual(result["verified"], 0)

    def test_replay_is_versioned_idempotent_and_network_free(self):
        snapshot = self.snapshot("team_match_stats", {
            "stats": {
                "home": {"total_shots": 12, "shots_on_target": 5, "ball_possession": 55, "corner_kicks": 4, "fouls": 0},
                "away": {"total_shots": 8, "shots_on_target": 2, "ball_possession": 45, "corner_kicks": 2, "fouls": 0},
            }
        })
        service = RawReplayService()
        first = service.replay(
            provider_slug="bsd_football",
            capability="team_match_stats",
            commit=True,
        )
        second = service.replay(
            provider_slug="bsd_football",
            capability="team_match_stats",
            commit=True,
        )
        third = service.replay(
            provider_slug="bsd_football",
            capability="team_match_stats",
            version="bsd_canonical_v2",
            commit=True,
        )
        self.assertEqual((first.accepted, second.skipped, third.accepted), (1, 1, 1))
        self.assertEqual(
            ProviderMatchStatisticsObservation.objects.filter(snapshot=snapshot).count(),
            2,
        )
        row = ProviderMatchStatisticsObservation.objects.filter(snapshot=snapshot).first()
        self.assertEqual(row.stats["home_shots"], 12)
        self.assertEqual(row.provenance["home_shots"]["snapshot_id"], snapshot.pk)
        audit = audit_replay_coverage(
            provider_slug="bsd_football",
            capability="team_match_stats",
            chunk_size=1,
        ).as_dict()
        self.assertEqual(audit["parsed_receipts"], 1)
        self.assertEqual(audit["canonical_matches"], 1)
        self.assertEqual(audit["incremental_matches_beyond_api_football"], 1)

    def test_replay_rejects_unverified_identity(self):
        snapshot = self.snapshot(
            "team_match_stats",
            {"stats": {"home": {"total_shots": 1}, "away": {"total_shots": 2}}},
            external_id="wrong-match",
        )
        result = RawReplayService().replay(
            provider_slug="bsd_football",
            capability="team_match_stats",
            commit=True,
        )
        self.assertEqual(result.rejected, 1)
        self.assertFalse(ProviderMatchStatisticsObservation.objects.filter(snapshot=snapshot).exists())
        self.assertEqual(
            ProviderNormalizationAttempt.objects.get(snapshot=snapshot).status,
            "rejected",
        )

    def test_event_replay_preserves_source_and_order(self):
        snapshot = self.snapshot("events", {
            "incidents": [
                {"id": 1, "type": "goal", "minute": 7, "home": True, "player_id": 9},
                {"id": 2, "type": "card", "minute": 12, "home": False, "text": "yellow"},
            ]
        })
        result = RawReplayService().replay(
            provider_slug="bsd_football",
            capability="events",
            commit=True,
        )
        self.assertEqual(result.accepted, 1)
        rows = list(ProviderMatchEventObservation.objects.filter(snapshot=snapshot).order_by("event_index"))
        self.assertEqual([row.event_type for row in rows], ["goal", "card"])
        self.assertEqual(rows[0].provenance["snapshot_id"], snapshot.pk)

    def test_capability_router_honors_priority_conflict_and_as_of(self):
        api_provider = Provider.objects.create(slug="api_football", name="API")
        ProviderCapability.objects.create(
            provider=api_provider,
            capability="team_match_stats",
            status="active",
            priority=10,
        )
        ProviderCapability.objects.create(
            provider=self.provider,
            capability="team_match_stats",
            status="active",
            priority=5,
        )
        early = timezone.now() - timedelta(hours=2)
        later = timezone.now() - timedelta(hours=1)
        raw = RawMatchData.objects.create(
            match=self.match,
            provider="api_football",
            data_type="statistics",
            data={},
        )
        RawMatchData.objects.filter(pk=raw.pk).update(fetched_at=early)
        raw.refresh_from_db()
        MatchStatistics.objects.create(
            match=self.match,
            provider="api_football",
            raw_source=raw,
            home_shots=10,
            away_shots=9,
        )
        snapshot = self.snapshot("team_match_stats", {"stats": {}})
        ProviderMatchStatisticsObservation.objects.create(
            snapshot=snapshot,
            provider=self.provider,
            match=self.match,
            external_match_id="bsd-1",
            normalization_version="bsd_v1",
            stats={"home_shots": 12, "away_shots": 7},
            conflicts={"away_shots": {"values": [7, 8]}},
            provenance={"home_shots": {"quality": "accepted"}},
            source_available_at=later,
        )
        router = MatchStatisticsRouter()
        current = router.route(self.match.pk)
        historical = router.route(self.match.pk, as_of=early + timedelta(minutes=1))
        self.assertEqual((current.value("home_shots"), current.provider("home_shots")), (12, "bsd_football"))
        self.assertEqual((current.value("away_shots"), current.provider("away_shots")), (9, "api_football"))
        self.assertEqual(historical.value("home_shots"), 10)

    def test_compact_product_projection_contains_no_raw_payload(self):
        ProviderCapability.objects.create(
            provider=self.provider,
            capability="team_match_stats",
            status="active",
            priority=5,
        )
        snapshot = self.snapshot(
            "team_match_stats",
            {"secret_provider_shape": {"large": [1, 2, 3]}},
        )
        ProviderMatchStatisticsObservation.objects.create(
            snapshot=snapshot,
            provider=self.provider,
            match=self.match,
            external_match_id="bsd-1",
            normalization_version="bsd_v1",
            stats={"home_shots": 4, "away_shots": 3},
            provenance={"home_shots": {"snapshot_id": snapshot.pk}},
            source_available_at=snapshot.fetched_at,
        )
        service = ProductProjectionService()
        candidate = service.build(self.match.pk, "team_match_stats", cutoff=timezone.now())
        self.assertEqual(candidate.quality_status, "partial")
        row, created = service.persist(candidate)
        self.assertTrue(created)
        self.assertEqual(row.payload["fields"]["home_shots"]["value"], 4)
        self.assertNotIn("secret_provider_shape", str(row.payload))

        payload = build_product_payload(now=timezone.now(), past_days=1, future_days=1)
        section = payload["sections"]["provider_data.ProviderProductProjection"]
        self.assertEqual(len(section["rows"]), 1)
        self.assertNotIn("provider_data.ProviderRawSnapshot", payload["sections"])

    def test_history_payload_is_separate_and_raw_free(self):
        now = timezone.now()
        payload = build_provider_history_payload(
            start=now - timedelta(days=1),
            end=now + timedelta(days=1),
            as_of=now,
        )
        self.assertEqual(payload["kind"], "provider_history_backfill")
        self.assertEqual(payload["sections"]["football.RawMatchData"]["rows"], [])
