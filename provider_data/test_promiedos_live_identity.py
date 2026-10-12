"""Offline verification of exact, repeated independent Promiedos native IDs."""
import io
from datetime import timedelta

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from football.models import Match, Season, Team, Tournament
from provider_data.adapters.promiedos import PROMIEDOS_TZ
from provider_data.models import Provider, ProviderMatchLink, ProviderRawSnapshot
from provider_data.services.promiedos_live_identity import (
    apply_promiedos_identity, evaluate_promiedos_identity,
)


class PromiedosIdentityTests(TestCase):
    def setUp(self):
        self.now = timezone.now().replace(second=0, microsecond=0)
        self.league = Tournament.objects.create(name="Premier League")
        self.season = Season.objects.create(tournament=self.league, name="2026")
        self.home = Team.objects.create(name="Alpha FC")
        self.away = Team.objects.create(name="Beta City")
        self.match = Match.objects.create(
            tournament=self.league, season=self.season,
            home_team=self.home, away_team=self.away,
            start_timestamp=self.now + timedelta(minutes=8),
            status="scheduled",
        )
        self.provider = Provider.objects.create(
            slug="promiedos", name="Promiedos", is_enabled=True,
        )
        self.link = ProviderMatchLink.objects.create(
            provider=self.provider, match=self.match,
            external_match_id="4321", external_home_team_id="101",
            external_away_team_id="102", external_tournament_id="501",
            source_kickoff=self.match.start_timestamp,
            external_home_name="Alpha", external_away_name="Beta City",
            is_safe=True, is_verified=False,
            resolution_method="exact", confidence=0.99,
        )

    def observe(self, *, age_minutes, ext_home="101", home="Alpha FC",
                league="Premier League", kickoff=None):
        kickoff = kickoff or self.match.start_timestamp
        payload = {"leagues": [{
            "id": 501, "name": league, "games": [{
                "id": 4321,
                "start_time": kickoff.astimezone(PROMIEDOS_TZ).strftime(
                    "%d-%m-%Y %H:%M",
                ),
                "teams": [
                    {"id": int(ext_home), "name": home},
                    {"id": 102, "name": "Beta City"},
                ],
                "scores": [0, 0],
                "status": {"enum": 1},
            }],
        }]}
        return ProviderRawSnapshot.objects.create(
            provider=self.provider, capability="fixtures",
            endpoint="/games/" + self.now.strftime("%d-%m-%Y"),
            request_key="games:" + self.now.date().isoformat(),
            semantic_status="success",
            fetched_at=self.now - timedelta(minutes=age_minutes),
            payload=payload,
        )

    def decisions(self):
        return evaluate_promiedos_identity(now=self.now)

    def test_two_stable_exact_observations_promote_native_id(self):
        older = self.observe(age_minutes=8)
        newer = self.observe(age_minutes=2)
        decisions = self.decisions()
        self.assertEqual(len(decisions), 1)
        self.assertEqual(decisions[0].status, "VERIFIABLE")
        self.assertEqual(set(decisions[0].snapshot_ids), {older.pk, newer.pk})
        self.assertEqual(apply_promiedos_identity(decisions, now=self.now), 1)
        self.link.refresh_from_db()
        self.assertTrue(self.link.is_verified)
        evidence = self.link.evidence["live_identity_verification"]
        self.assertEqual(set(evidence["observation_ids"]), {older.pk, newer.pk})
        self.assertEqual(apply_promiedos_identity(decisions, now=self.now), 0)

    def test_single_observation_does_not_verify(self):
        self.observe(age_minutes=1)
        self.assertEqual(self.decisions()[0].status, "INSUFFICIENT_EXACT_EVIDENCE")

    def test_suspicious_reversed_or_changed_source_team_id_blocks(self):
        self.observe(age_minutes=8)
        self.observe(age_minutes=2, ext_home="999")
        self.assertEqual(self.decisions()[0].status, "LATEST_SOURCE_DRIFT")

    def test_source_name_disagreement_blocks(self):
        self.observe(age_minutes=8)
        self.observe(age_minutes=2, home="Different Club")
        self.assertEqual(self.decisions()[0].status, "LATEST_SOURCE_DRIFT")

    def test_league_disagreement_blocks(self):
        self.observe(age_minutes=8)
        self.observe(age_minutes=2, league="Women's Premier League")
        self.assertEqual(self.decisions()[0].status, "LATEST_SOURCE_DRIFT")

    def test_fuzzy_identity_does_not_become_verified(self):
        self.link.resolution_method = "fuzzy"
        self.link.save(update_fields=["resolution_method"])
        self.observe(age_minutes=8)
        self.observe(age_minutes=2)
        self.assertEqual(self.decisions()[0].status, "NOT_EXACT")

    def test_ambiguous_duplicate_canonical_match_blocks(self):
        Match.objects.create(
            tournament=self.league, season=self.season,
            home_team=self.home, away_team=self.away,
            start_timestamp=self.match.start_timestamp,
            status="scheduled",
        )
        self.observe(age_minutes=8)
        self.observe(age_minutes=2)
        self.assertEqual(self.decisions()[0].status, "AMBIGUOUS_MATCH")

    def test_revalidation_blocks_source_drift_between_preview_and_apply(self):
        self.observe(age_minutes=8)
        self.observe(age_minutes=2)
        decisions = self.decisions()
        self.link.external_home_team_id = "999"
        self.link.save(update_fields=["external_home_team_id"])
        self.assertEqual(apply_promiedos_identity(decisions, now=self.now), 0)

    def test_revalidation_blocks_removed_safe_status(self):
        self.observe(age_minutes=8)
        self.observe(age_minutes=2)
        decisions = self.decisions()
        self.link.is_safe = False
        self.link.save(update_fields=["is_safe"])
        self.assertEqual(apply_promiedos_identity(decisions, now=self.now), 0)

    def test_disabled_provider_never_promotes(self):
        self.observe(age_minutes=8)
        self.observe(age_minutes=2)
        self.provider.is_enabled = False
        self.provider.save(update_fields=["is_enabled"])
        self.assertEqual(self.decisions(), [])

    def test_cli_default_preview_and_explicit_apply(self):
        self.observe(age_minutes=8)
        self.observe(age_minutes=2)
        output = io.StringIO()
        call_command("verify_promiedos_live_identity", stdout=output)
        self.assertIn("verifiable=1", output.getvalue())
        self.link.refresh_from_db()
        self.assertFalse(self.link.is_verified)
        output = io.StringIO()
        call_command("verify_promiedos_live_identity", "--apply", stdout=output)
        self.assertIn("verified=1", output.getvalue())
        self.link.refresh_from_db()
        self.assertTrue(self.link.is_verified)
