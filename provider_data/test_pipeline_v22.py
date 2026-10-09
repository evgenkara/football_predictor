from datetime import timedelta
from concurrent.futures import ThreadPoolExecutor

from django.db import close_old_connections
from django.test import TestCase, TransactionTestCase
from django.utils import timezone

from football.models import Match, MatchStatistics, RawMatchData, Season, Team, Tournament
from predictions.services.product_sync import build_product_payload
from provider_data.adapters.base import AdapterResponse, EndpointDefinition, ProviderAdapter
from provider_data.adapters.registry import AdapterRegistry
from provider_data.models import (
    CollectionLane,
    Provider,
    ProviderCapability,
    ProviderCollectionTask,
    ProviderEndpoint,
    ProviderMatchLink,
    ProviderMatchStatisticsObservation,
    ProviderProductProjection,
    ProviderQuotaPolicy,
    ProviderRequestReservation,
    ProviderRawSnapshot,
    QuotaWindowKind,
)
from provider_data.services.autonomous_planner import AutonomousCollectionPlanner
from provider_data.services.executor import ProviderTaskExecutor
from provider_data.services.scheduler import AdaptiveCollectionScheduler


class AutonomousPipelineTests(TestCase):
    def setUp(self):
        self.now = timezone.now()
        home = Team.objects.create(name="Home")
        away = Team.objects.create(name="Away")
        tournament = Tournament.objects.create(name="League")
        season = Season.objects.create(tournament=tournament, name="2026")
        self.match = Match.objects.create(
            home_team=home,
            away_team=away,
            tournament=tournament,
            season=season,
            start_timestamp=self.now - timedelta(days=1),
            status="finished",
        )

    def provider(self, slug, *, cost=1, priority=10, safe=True, owner="v2"):
        provider = Provider.objects.create(slug=slug, name=slug)
        ProviderCapability.objects.create(
            provider=provider,
            capability="team_match_stats",
            status="active",
            priority=priority,
            supports_history=True,
            supports_postmatch=True,
            supports_live=True,
            supports_prematch=False,
        )
        endpoint = ProviderEndpoint.objects.create(
            provider=provider,
            key="statistics",
            capability="team_match_stats",
            path_template="/events/{match_id}/stats/",
            quota_cost=cost,
            metadata={"collection_owner": owner, "implementation_status": "implemented"},
        )
        ProviderQuotaPolicy.objects.create(
            provider=provider,
            name="daily",
            window_kind=QuotaWindowKind.CALENDAR_DAY,
            limit_units=100,
        )
        ProviderMatchLink.objects.create(
            provider=provider,
            match=self.match,
            external_match_id=f"{slug}-1",
            is_safe=safe,
            is_verified=safe,
        )
        return provider, endpoint

    @staticmethod
    def complete_stats():
        return {
            "home_shots": 10, "away_shots": 9,
            "home_shots_on_goal": 4, "away_shots_on_goal": 3,
            "home_possession": 51, "away_possession": 49,
            "home_corners": 5, "away_corners": 4,
            "home_fouls": 8, "away_fouls": 10,
        }

    def test_cheapest_safe_provider_wins_overlap(self):
        self.provider("api_football", cost=3, priority=1)
        self.provider("bsd_football", cost=1, priority=20)
        result = AutonomousCollectionPlanner().plan(now=self.now, commit=True)
        task = ProviderCollectionTask.objects.get(capability="team_match_stats")
        self.assertEqual(task.provider.slug, "bsd_football")
        self.assertEqual(result.created, 1)
        self.assertEqual(task.checkpoint["gap_reason"], "missing")

    def test_complete_statistics_do_not_create_task(self):
        self.provider("bsd_football")
        raw = RawMatchData.objects.create(
            match=self.match,
            provider="api_football",
            data_type=RawMatchData.DataType.STATISTICS,
            data={},
        )
        MatchStatistics.objects.create(
            match=self.match,
            provider="api_football",
            raw_source=raw,
            **self.complete_stats(),
        )
        AutonomousCollectionPlanner().plan(now=timezone.now(), commit=True)
        self.assertFalse(ProviderCollectionTask.objects.filter(
            capability="team_match_stats",
        ).exists())

    def test_partial_statistics_create_reasoned_task(self):
        provider, _ = self.provider("bsd_football")
        snapshot = ProviderRawSnapshot.objects.create(
            provider=provider,
            capability="team_match_stats",
            external_match_id="bsd_football-1",
            payload={},
            semantic_status="success",
        )
        ProviderMatchStatisticsObservation.objects.create(
            snapshot=snapshot,
            provider=provider,
            match=self.match,
            external_match_id="bsd_football-1",
            normalization_version="partial_v1",
            stats={
                "home_shots": 2, "away_shots": 3,
                "home_corners": 1, "away_corners": 1,
                "home_fouls": 4, "away_fouls": 5,
                "home_offsides": 0, "away_offsides": 1,
                "home_possession": 50, "away_possession": 50,
            },
            available_pair_count=5,
            is_complete=False,
            source_available_at=self.now,
        )
        AutonomousCollectionPlanner().plan(now=self.now, commit=True)
        task = ProviderCollectionTask.objects.get(capability="team_match_stats")
        self.assertEqual(task.checkpoint["gap_reason"], "partial")
        self.assertEqual(task.expected_gain, 0.6)

    def test_legacy_overlap_guard_is_fail_closed(self):
        self.provider("bsd_football", owner="legacy")
        result = AutonomousCollectionPlanner().plan(now=self.now, commit=True)
        self.assertFalse(ProviderCollectionTask.objects.exists())
        self.assertGreater(result.blocked, 0)

    def test_dry_run_allocates_only_spendable_quota_and_reports_cost(self):
        provider, _ = self.provider("bsd_football")
        policy = ProviderQuotaPolicy.objects.get(provider=provider)
        policy.limit_units = 1
        policy.save(update_fields=["limit_units"])
        second = Match.objects.create(
            home_team=self.match.home_team,
            away_team=self.match.away_team,
            tournament=self.match.tournament,
            season=self.match.season,
            start_timestamp=self.now - timedelta(days=2),
            status="finished",
        )
        ProviderMatchLink.objects.create(
            provider=provider,
            match=second,
            external_match_id="bsd_football-2",
            is_safe=True,
            is_verified=True,
        )
        result = AutonomousCollectionPlanner().plan(now=self.now, commit=False)
        selected_stats = [
            row for row in result.tasks
            if row["capability"] == "team_match_stats" and row["status"] == "planned"
        ]
        self.assertEqual(len(selected_stats), 1)
        self.assertEqual(result.quota_estimate, {"bsd_football": 1})
        self.assertFalse(ProviderCollectionTask.objects.exists())

    def test_unsafe_bsd_identity_never_reaches_projection(self):
        provider, endpoint = self.provider("bsd_football", safe=False)
        task = ProviderCollectionTask.objects.create(
            provider=provider,
            endpoint=endpoint,
            match=self.match,
            capability="team_match_stats",
            lane=CollectionLane.HISTORICAL,
            dedupe_key="unsafe-bsd",
            request_params={"path_values": {"match_id": "bsd_football-1"}},
            checkpoint={"identity": {"external_match_id": "bsd_football-1"}},
        )

        class FakeBSD(ProviderAdapter):
            slug = "bsd_football"
            endpoints = (EndpointDefinition(
                "statistics", "team_match_stats", "/events/{match_id}/stats/",
            ),)

            def execute(self, request):
                payload = {"stats": {
                    "home": {"total_shots": 10},
                    "away": {"total_shots": 9},
                }}
                return AdapterResponse(200, payload, b"{}", {}, "success")

        registry = AdapterRegistry()
        registry.register(FakeBSD)
        ProviderTaskExecutor(registry=registry).execute(task.pk, worker_id="w")
        task.refresh_from_db()
        self.assertEqual(task.checkpoint["normalization"], "identity_rejected")
        self.assertFalse(ProviderProductProjection.objects.exists())

    def test_429_persists_failure_and_blocks_restart_during_cooldown(self):
        provider, endpoint = self.provider("bsd_football")
        task = ProviderCollectionTask.objects.create(
            provider=provider,
            endpoint=endpoint,
            match=self.match,
            capability="team_match_stats",
            lane=CollectionLane.HISTORICAL,
            dedupe_key="rate-limited-bsd",
            request_params={"path_values": {"match_id": "bsd_football-1"}},
            checkpoint={"identity": {"external_match_id": "bsd_football-1"}},
        )

        class RateLimitedBSD(ProviderAdapter):
            slug = "bsd_football"
            endpoints = (EndpointDefinition(
                "statistics", "team_match_stats", "/events/{match_id}/stats/",
            ),)

            def execute(self, request):
                return AdapterResponse(
                    429, {"error": "slow down"}, b"{}",
                    {"Retry-After": "120"}, "rate_limited", "limited",
                )

        registry = AdapterRegistry()
        registry.register(RateLimitedBSD)
        ProviderTaskExecutor(registry=registry).execute(task.pk, worker_id="w")
        task.refresh_from_db()
        reservation = ProviderRequestReservation.objects.get()
        self.assertEqual(task.status, "retry")
        self.assertEqual(reservation.status, "rate_limited")
        restart = AdaptiveCollectionScheduler().plan(
            now=timezone.now() + timedelta(seconds=61),
        )
        self.assertEqual(len(restart), 1)
        self.assertFalse(restart[0].allowed)
        self.assertEqual(restart[0].reason, "cooldown")

    def test_end_to_end_task_to_normalization_projection_and_product_sync(self):
        self.provider("bsd_football")
        AutonomousCollectionPlanner().plan(now=self.now, commit=True)
        task = ProviderCollectionTask.objects.get(capability="team_match_stats")

        class FakeBSD(ProviderAdapter):
            slug = "bsd_football"
            endpoints = (EndpointDefinition(
                "statistics", "team_match_stats", "/events/{match_id}/stats/",
            ),)

            def execute(self, request):
                payload = {"stats": {
                    "home": {
                        "total_shots": 10, "shots_on_target": 4,
                        "ball_possession": 51, "corner_kicks": 5, "fouls": 8,
                    },
                    "away": {
                        "total_shots": 9, "shots_on_target": 3,
                        "ball_possession": 49, "corner_kicks": 4, "fouls": 10,
                    },
                }}
                return AdapterResponse(200, payload, b'{"stats":true}', {}, "success")

        registry = AdapterRegistry()
        registry.register(FakeBSD)
        _, _, snapshot = ProviderTaskExecutor(registry=registry).execute(
            task.pk, worker_id="worker-1", now=self.now,
        )
        task.refresh_from_db()
        projection = ProviderProductProjection.objects.get()
        self.assertEqual(task.status, "complete")
        self.assertEqual(task.checkpoint["normalization"], "accepted")
        self.assertEqual(task.checkpoint["projection"], "persisted")
        self.assertEqual(projection.source_snapshot_id, None)
        self.assertEqual(snapshot.external_match_id, "bsd_football-1")
        payload = build_product_payload(now=timezone.now(), past_days=2, future_days=1)
        rows = payload["sections"]["provider_data.ProviderProductProjection"]["rows"]
        self.assertEqual(len(rows), 1)
        self.assertNotIn("secret_provider_shape", str(rows[0]))


class MultiWorkerLeaseTests(TransactionTestCase):
    reset_sequences = True

    def test_two_workers_cannot_claim_or_debit_the_same_task(self):
        now = timezone.now()
        home = Team.objects.create(name="Home")
        away = Team.objects.create(name="Away")
        tournament = Tournament.objects.create(name="League")
        season = Season.objects.create(tournament=tournament, name="2026")
        match = Match.objects.create(
            home_team=home, away_team=away, tournament=tournament, season=season,
            start_timestamp=now, status="live",
        )
        provider = Provider.objects.create(slug="lease_provider", name="Lease")
        endpoint = ProviderEndpoint.objects.create(
            provider=provider, key="statistics", capability="team_match_stats",
            path_template="/stats/{match_id}", quota_cost=1,
        )
        ProviderQuotaPolicy.objects.create(
            provider=provider, name="daily",
            window_kind=QuotaWindowKind.CALENDAR_DAY, limit_units=10,
        )
        task = ProviderCollectionTask.objects.create(
            provider=provider, endpoint=endpoint, match=match,
            capability="team_match_stats", lane=CollectionLane.LIVE,
            dedupe_key="one-request",
        )

        def claim(worker):
            close_old_connections()
            try:
                AdaptiveCollectionScheduler().claim(task.pk, worker_id=worker)
                return True
            except ValueError:
                return False
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(claim, ("worker-a", "worker-b")))
        self.assertEqual(sum(results), 1)
        self.assertEqual(ProviderRequestReservation.objects.count(), 1)
