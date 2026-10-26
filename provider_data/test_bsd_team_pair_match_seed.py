"""Verified BSD team pairs bootstrap match matching without name fuzzy proof."""
import json
from datetime import timedelta
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.contenttypes.models import ContentType
from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from football.models import ExternalTeamId, Match, Season, Team, Tournament
from provider_data.management.commands.resolve_bsd_global_identity import (
    strict_verified_pair,
)
from provider_data.models import Provider, ProviderEntityLink, ProviderMatchLink


class VerifiedTeamPairSeedTests(TestCase):
    def setUp(self):
        self.at = timezone.now().replace(microsecond=0)
        self.bsd = Provider.objects.create(slug="bsd_football", name="BSD")
        self.h = Team.objects.create(name="Completely Translated Home")
        self.a = Team.objects.create(name="Unrelated Translated Away")
        ExternalTeamId.objects.create(
            team=self.h, provider="api_football", external_id="2001",
        )
        ExternalTeamId.objects.create(
            team=self.a, provider="api_football", external_id="2002",
        )
        ct = ContentType.objects.get_for_model(Team)
        for bsd_id, club in (("501", self.h), ("502", self.a)):
            ProviderEntityLink.objects.create(
                provider=self.bsd, entity_type="team",
                external_id=bsd_id, external_name="Native " + bsd_id,
                decision="accepted", is_verified=True,
                canonical_content_type=ct, canonical_object_id=club.pk,
            )
        league = Tournament.objects.create(name="Proof League")
        season = Season.objects.create(tournament=league, name="2026")
        self.m = Match.objects.create(
            home_team=self.h, away_team=self.a,
            tournament=league, season=season,
            start_timestamp=self.at,
            status="finished", home_score=2, away_score=1,
        )
        self.evidence = {
            "kickoff": self.at.isoformat(),
            "home_team_id": "501", "away_team_id": "502",
            "home_name": "Foreign Language Source Home",
            "away_name": "Foreign Language Source Away",
            "league_id": "88", "season_id": "2026",
            "home_score": 2, "away_score": 1,
        }

    def event(self, eid="7001", evidence=None):
        return ProviderEntityLink.objects.create(
            provider=self.bsd, entity_type="match",
            external_id=eid, evidence=evidence or self.evidence,
        )

    def run_preview(self):
        with TemporaryDirectory() as state:
            with patch("requests.sessions.Session.request",
                       side_effect=AssertionError("No provider HTTP")):
                call_command(
                    "resolve_bsd_global_identity",
                    "--state-dir", state, "--max-passes", "1",
                    stdout=StringIO(),
                )
            path = Path(state) / "pass_01" / "accepted.jsonl"
            return [
                json.loads(line) for line in path.read_text().splitlines()
                if line.strip()
            ] if path.exists() else []

    def test_verified_native_home_away_pair_matches_without_names(self):
        self.event()
        pairs = self.run_preview()
        self.assertEqual(len(pairs), 1)
        item = pairs[0]
        self.assertEqual(item["external_match_id"], "7001")
        self.assertEqual(item["canonical_match_id"], self.m.pk)
        self.assertEqual(item["id_hits"], 2)
        self.assertTrue(item["team_pair_verified"])
        self.assertLessEqual(item["kickoff_delta_seconds"], 300)
        self.assertEqual(ProviderMatchLink.objects.count(), 0)

    def test_conflicting_final_score_never_matches(self):
        self.event(evidence={**self.evidence, "home_score": 4})
        self.assertEqual(self.run_preview(), [])

    def test_kickoff_outside_five_minutes_never_matches(self):
        self.event(evidence={
            **self.evidence,
            "kickoff": (self.at + timedelta(minutes=6)).isoformat(),
        })
        self.assertEqual(self.run_preview(), [])

    def test_two_canonical_fixtures_same_verified_pair_are_ambiguous(self):
        self.event()
        Match.objects.create(
            home_team=self.h, away_team=self.a,
            tournament=self.m.tournament, season=self.m.season,
            start_timestamp=self.at + timedelta(seconds=45),
            status="finished", home_score=2, away_score=1,
        )
        self.assertEqual(self.run_preview(), [])

    def test_two_bsd_fixtures_claiming_one_canonical_are_excluded(self):
        self.event("7001")
        self.event("7002")
        self.assertEqual(self.run_preview(), [])

    def test_known_wrong_ids_cannot_be_overridden_by_perfect_names(self):
        self.event(evidence={
            **self.evidence, "home_team_id": "502",
            "away_team_id": "501",
            "home_name": self.h.name, "away_name": self.a.name,
        })
        self.assertEqual(self.run_preview(), [])

    def test_strict_pair_requires_both_independent_verified_teams(self):
        self.event()
        ProviderEntityLink.objects.filter(
            provider=self.bsd, entity_type="team", external_id="502",
        ).update(is_verified=False)
        self.assertEqual(self.run_preview(), [])

    def test_pair_eligibility_only_after_all_proof_fields(self):
        data = {
            "confirmed_pair": True, "id_hits": 2, "id_conflicts": 0,
            "league_conflict": False, "score_match": None,
            "dt": 299,
        }
        self.assertTrue(strict_verified_pair(data))
        self.assertFalse(strict_verified_pair({**data, "dt": 301}))
        self.assertFalse(strict_verified_pair({**data, "score_match": False}))
        self.assertFalse(strict_verified_pair({**data, "id_hits": 1}))
        self.assertFalse(strict_verified_pair({**data, "league_conflict": True}))
