"""Offline multi-provider LIVE scoreboard recovery tests; zero API requests."""
from datetime import timedelta

from django.core.management import call_command
from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from football.models import (
    Match, RawMatchData, Season, Team, Tournament,
)
from provider_data.models import (
    Provider, ProviderMatchLink, ProviderRawSnapshot,
)
from provider_data.services.verified_live_scores import (
    apply_live_scores, evaluate_live_scores, extract_scores,
)


class SourceParsingTests(SimpleTestCase):
    def test_promiedos_native_scores_and_duplicate_rejection(self):
        packet = {"leagues": [{"games": [
            {"id": 2, "status": {"enum": 2}, "scores": [1, 0]},
            {"id": 3, "status": {"enum": 3}, "scores": [2, 1]},
            {"id": 2, "status": {"enum": 2}, "scores": [2, 0]},
            {"id": 4, "status": {"enum": 2}, "scores": [-1, 0]},
            {"id": 5, "status": {"enum": 2}, "scores": [True, 0]},
            {"id": 6, "status": {"enum": 2}, "scores": [1, 1]},
        ]}]}
        self.assertEqual(extract_scores("promiedos", packet), {"6": (1, 1)})

    def test_pfl_scores_and_terminal_rejection(self):
        packet = {"tours": [{"matches": [
            {"matchId": 9, "score": {"home": 2, "away": 1, "finished": False}},
            {"matchId": 10, "score": {"home": 3, "away": 0, "finished": True}},
        ]}]}
        self.assertEqual(extract_scores("pfl_official", packet), {"9": (2, 1)})


class VerifiedLiveRecoveryTests(TestCase):
    def setUp(self):
        self.now = timezone.now()
        league = Tournament.objects.create(name="Independent LIVE test")
        season = Season.objects.create(name="2026", tournament=league)
        home = Team.objects.create(name="Home")
        away = Team.objects.create(name="Away")
        self.match = Match.objects.create(
            tournament=league, season=season, home_team=home, away_team=away,
            start_timestamp=self.now - timedelta(minutes=30),
            status="live", home_score=0, away_score=0,
        )
        self.provider = Provider.objects.create(
            slug="promiedos", name="Promiedos", is_enabled=True,
        )
        self.link = ProviderMatchLink.objects.create(
            provider=self.provider, match=self.match, external_match_id="7788",
            is_safe=True, is_verified=True,
            source_kickoff=self.match.start_timestamp,
        )
        self.snapshot = ProviderRawSnapshot.objects.create(
            provider=self.provider, capability="fixtures",
            request_key="games:" + self.now.date().isoformat(),
            endpoint="/games/today",
            semantic_status="success",
            fetched_at=self.now - timedelta(minutes=1),
            payload={"leagues": [{"games": [{
                "id": 7788, "status": {"enum": 2}, "scores": [1, 0],
            }]}]},
        )
        self.raw = RawMatchData.objects.create(
            match=self.match, provider="api_football", data_type="fixture",
            data={"response": []},
        )
        RawMatchData.objects.filter(pk=self.raw.pk).update(
            fetched_at=self.now - timedelta(minutes=6)
        )

    def test_fresh_verified_score_reaches_canonical_without_http(self):
        plans = evaluate_live_scores(now=self.now)
        self.assertEqual(len(plans), 1)
        self.assertEqual(plans[0].status, "ELIGIBLE")
        self.assertEqual(plans[0].score, (1, 0))
        self.assertEqual(apply_live_scores(plans, now=self.now), 1)
        self.match.refresh_from_db()
        self.assertEqual((self.match.home_score, self.match.away_score), (1, 0))
        self.assertEqual(self.match.raw_data["provider_live_score"]["provider"], "promiedos")
        self.assertEqual(apply_live_scores(plans, now=self.now), 0)

    def test_unverified_match_identity_blocks_update(self):
        self.link.is_verified = False
        self.link.save(update_fields=["is_verified"])
        self.assertEqual(evaluate_live_scores(now=self.now), [])

    def test_newer_api_football_score_is_authoritative(self):
        RawMatchData.objects.filter(pk=self.raw.pk).update(fetched_at=self.now)
        plan = evaluate_live_scores(now=self.now)
        self.assertEqual(plan[0].status, "API_NEWER")
        self.assertEqual(apply_live_scores(plan, now=self.now), 0)

    def test_existing_goals_never_regress(self):
        self.match.home_score = 2
        self.match.save(update_fields=["home_score"])
        plan = evaluate_live_scores(now=self.now)
        self.assertEqual(plan[0].status, "SCORE_REGRESSION")

    def test_terminal_match_never_resurrects(self):
        self.match.status = "finished"
        self.match.save(update_fields=["status"])
        self.assertEqual(evaluate_live_scores(now=self.now), [])

    def test_kickoff_identity_mismatch_blocks_fallback(self):
        self.link.source_kickoff = self.now - timedelta(hours=2)
        self.link.save(update_fields=["source_kickoff"])
        self.assertEqual(evaluate_live_scores(now=self.now), [])

    def test_stale_provider_does_not_override(self):
        ProviderRawSnapshot.objects.filter(pk=self.snapshot.pk).update(
            fetched_at=self.now - timedelta(minutes=20)
        )
        self.assertEqual(evaluate_live_scores(now=self.now), [])

    def test_inconsistent_independent_providers_are_rejected(self):
        pfl = Provider.objects.create(
            slug="pfl_official", name="PFL", is_enabled=True,
        )
        ProviderMatchLink.objects.create(
            provider=pfl, match=self.match, external_match_id="9988",
            is_safe=True, is_verified=True,
            source_kickoff=self.match.start_timestamp,
        )
        ProviderRawSnapshot.objects.create(
            provider=pfl, capability="fixtures",
            request_key="pfl:/calendar-json/1",
            endpoint="/calendar-json/1",
            semantic_status="success",
            fetched_at=self.now - timedelta(minutes=1),
            payload={"tours": [{"matches": [{
                "matchId": 9988,
                "score": {"home": 2, "away": 0, "finished": False},
            }]}]},
        )
        result = evaluate_live_scores(now=self.now)
        self.assertEqual(result[0].status, "SOURCE_CONFLICT")
        self.assertEqual(apply_live_scores(result, now=self.now), 0)

    def test_preview_is_read_only_and_apply_runs(self):
        call_command("sync_verified_provider_live_scores")
        self.match.refresh_from_db()
        self.assertEqual(self.match.home_score, 0)
        call_command("sync_verified_provider_live_scores", apply=True)
        self.match.refresh_from_db()
        self.assertEqual(self.match.home_score, 1)

    def test_disabled_provider_not_used(self):
        self.provider.is_enabled = False
        self.provider.save(update_fields=["is_enabled"])
        self.assertEqual(evaluate_live_scores(now=self.now), [])
