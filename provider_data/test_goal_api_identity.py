"""Offline GOAL -> API-Football identity proof and negative safety cases."""
from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from football.models import ExternalMatchId, Match, RawMatchData, Season, Team, Tournament
from provider_data.models import Provider, ProviderMatchLink
from provider_data.management.commands.verify_goal_api_identity import verify


class GoalApiIndependentIdentityTests(TestCase):
    def setUp(self):
        self.now = timezone.now().replace(microsecond=0)
        tournament = Tournament.objects.create(name="GOAL proof test")
        season = Season.objects.create(tournament=tournament, name="2026")
        home = Team.objects.create(name="Northern United")
        away = Team.objects.create(name="Southern Town")
        self.match = Match.objects.create(
            tournament=tournament, season=season,
            home_team=home, away_team=away,
            start_timestamp=self.now - timedelta(hours=3),
            status="finished", home_score=1, away_score=0,
        )
        self.provider = Provider.objects.create(
            slug="goal_api", name="GOAL", is_enabled=True,
        )
        ExternalMatchId.objects.create(
            match=self.match, provider="api_football", external_id="123456",
        )
        self.link = ProviderMatchLink.objects.create(
            provider=self.provider, match=self.match,
            external_match_id="goal-777",
            external_home_team_id="11", external_away_team_id="22",
            external_home_name=home.name, external_away_name=away.name,
            source_kickoff=self.match.start_timestamp,
            is_safe=True, is_verified=False,
            evidence={
                "resolver_version": "goal_exact_v1",
                "apiId": 123456,
                "source_home_key": "northern united",
                "source_away_key": "southern town",
                "canonical_home_key": "northern united",
                "canonical_away_key": "southern town",
            },
        )

    def test_corroborated_identity_verified_without_network(self):
        self.assertEqual(verify(apply=False)["ready"], 1)
        self.link.refresh_from_db()
        self.assertFalse(self.link.is_verified)
        out = verify(apply=True)
        self.assertEqual(out["verified_links"], 1)
        self.assertEqual(out["http"], 0)
        self.assertEqual(out["model_promotions"], 0)
        self.link.refresh_from_db()
        self.assertTrue(self.link.is_verified)
        self.assertEqual(
            self.link.evidence["verified_rule"],
            "goal_api_football_id_exact_teams_kickoff_v1",
        )
        self.assertEqual(verify(apply=True).get("verified_links", 0), 0)

    def test_provable_fixture_not_starved_by_newer_unverifiable_links(self):
        second_home = Team.objects.create(name="Unverified East")
        second_away = Team.objects.create(name="Unverified West")
        other = Match.objects.create(
            tournament=self.match.tournament, season=self.match.season,
            home_team=second_home, away_team=second_away,
            start_timestamp=self.now - timedelta(minutes=10),
            status="finished", home_score=0, away_score=0,
        )
        ProviderMatchLink.objects.create(
            provider=self.provider, match=other,
            external_match_id="goal-no-api-confirmation",
            external_home_team_id="33", external_away_team_id="44",
            external_home_name=second_home.name,
            external_away_name=second_away.name,
            source_kickoff=other.start_timestamp,
            is_safe=True, is_verified=False,
            evidence={
                "resolver_version": "goal_exact_v1",
                "apiId": 998877,
            },
        )
        # One slot must go to the actual independently provable fixture,
        # not the newer link whose API-Football ID is absent.
        out = verify(apply=True, limit=1)
        self.assertEqual(out["candidates"], 1)
        self.assertEqual(out["verified_links"], 1)
        self.link.refresh_from_db()
        self.assertTrue(self.link.is_verified)

    def test_string_json_api_id_matches_independent_text_id(self):
        evidence = dict(self.link.evidence)
        evidence["apiId"] = "123456"
        self.link.evidence = evidence
        self.link.save(update_fields=["evidence"])
        self.assertEqual(verify(apply=True, limit=1)["verified_links"], 1)

    def test_missing_independent_api_football_id_remains_blocked(self):
        evidence = dict(self.link.evidence)
        evidence["apiId"] = 999999
        self.link.evidence = evidence
        self.link.save(update_fields=["evidence"])
        self.assertEqual(verify(apply=True).get("verified_links", 0), 0)
        self.link.refresh_from_db()
        self.assertFalse(self.link.is_verified)

    def test_reversed_or_stale_kickoff_remains_blocked(self):
        self.link.external_home_name, self.link.external_away_name = (
            self.link.external_away_name, self.link.external_home_name,
        )
        self.link.save(update_fields=[
            "external_home_name", "external_away_name",
        ])
        self.assertEqual(verify(apply=True).get("verified_links", 0), 0)
        self.link.external_home_name, self.link.external_away_name = (
            self.link.external_away_name, self.link.external_home_name,
        )
        self.link.source_kickoff += timedelta(minutes=6)
        self.link.save(update_fields=[
            "external_home_name", "external_away_name", "source_kickoff",
        ])
        self.assertEqual(verify(apply=True).get("verified_links", 0), 0)

    def test_two_goal_events_claiming_same_match_are_rejected(self):
        ProviderMatchLink.objects.create(
            provider=self.provider, match=self.match,
            external_match_id="goal-778",
            external_home_team_id="11", external_away_team_id="22",
            external_home_name=self.link.external_home_name,
            external_away_name=self.link.external_away_name,
            source_kickoff=self.link.source_kickoff,
            is_safe=True, is_verified=False,
            evidence=dict(self.link.evidence),
        )
        self.assertEqual(verify(apply=True).get("verified_links", 0), 0)


    def _saved_api_fixture(self, *, fixture_id=123456, offset_seconds=0,
                           home="Northern United", away="Southern Town"):
        RawMatchData.objects.update_or_create(
            match=self.match, provider="api_football", data_type="fixture",
            defaults={"data": {"response": [{
                "fixture": {
                    "id": fixture_id,
                    "date": (self.match.start_timestamp
                             + timedelta(seconds=offset_seconds)).isoformat(),
                },
                "teams": {"home": {"name": home}, "away": {"name": away}},
            }]}}
        )

    def test_saved_independent_fixture_proves_goal_without_crosswalk(self):
        from unittest.mock import patch
        ExternalMatchId.objects.filter(match=self.match).delete()
        self._saved_api_fixture()
        with patch("requests.sessions.Session.request",
                   side_effect=AssertionError("GOAL verification made HTTP")):
            self.assertEqual(verify(apply=False)["ready"], 1)
            self.assertFalse(self.link.is_verified)
            result = verify(apply=True)
        self.assertEqual(result["verified_links"], 1)
        self.assertEqual(result["http"], 0)
        self.link.refresh_from_db()
        self.assertEqual(
            self.link.evidence["independent_id_source"],
            "RawMatchData.api_football.fixture",
        )
        self.assertEqual(
            self.link.evidence["verified_rule"],
            "goal_api_independent_saved_api_fixture_v1",
        )

    def test_saved_fixture_id_date_and_oriented_team_must_agree(self):
        ExternalMatchId.objects.filter(match=self.match).delete()
        for kw in (
            {"fixture_id": 999999},
            {"offset_seconds": 180},
            {"home": "Southern Town", "away": "Northern United"},
        ):
            self._saved_api_fixture(**kw)
            self.assertEqual(verify(apply=True).get("verified_links", 0), 0)
            self.link.refresh_from_db()
            self.assertFalse(self.link.is_verified)

    def test_saved_fixture_cannot_override_conflicting_independent_id(self):
        ExternalMatchId.objects.filter(match=self.match).update(external_id="222222")
        self._saved_api_fixture()
        self.assertEqual(verify(apply=True).get("verified_links", 0), 0)
        self.link.refresh_from_db()
        self.assertFalse(self.link.is_verified)

    def test_match_pk_is_not_goal_identity_evidence(self):
        ExternalMatchId.objects.filter(match=self.match).delete()
        evidence = dict(self.link.evidence)
        evidence["apiId"] = self.match.pk
        self.link.evidence = evidence
        self.link.save(update_fields=["evidence"])
        self.assertEqual(verify(apply=True).get("verified_links", 0), 0)
