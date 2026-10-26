"""Source-proven BSD/API league, club, fixture anchors without provider HTTP."""
from io import StringIO
from unittest.mock import patch

from django.contrib.contenttypes.models import ContentType
from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone
from datetime import timedelta

from football.models import (
    ExternalTeamId, ExternalTournamentId, Match, Season, Team, Tournament,
)
from provider_data.management.commands.resolve_bsd_global_identity import (
    verified_bsd_tournament_anchors,
)
from provider_data.models import Provider, ProviderEntityLink, ProviderMatchLink
from provider_data.services.bsd_tournament_identity_bridge import (
    apply_tournament_candidates, tournament_candidates, RULE,
)


class BSDUnifiedTournamentRegistryTests(TestCase):
    def setUp(self):
        self.bsd = Provider.objects.create(
            slug="bsd_football", name="BSD", is_enabled=True,
        )
        self.competition = Tournament.objects.create(
            name="Translated League", country_code="JP",
        )
        self.season = Season.objects.create(
            tournament=self.competition, name="2026",
        )
        ExternalTournamentId.objects.create(
            provider="api_football", external_id="2001",
            tournament=self.competition,
        )
        self.source = ProviderEntityLink.objects.create(
            provider=self.bsd, entity_type="tournament",
            external_id="55", external_name="Native League",
            evidence={"country_code": "JP"},
        )
        self.clubs = [
            Team.objects.create(name=f"Official Club {n}", country_code="")
            for n in range(3)
        ]
        for i, club in enumerate(self.clubs):
            ExternalTeamId.objects.create(
                provider="api_football", external_id=str(1001 + i),
                team=club,
            )
            ProviderEntityLink.objects.create(
                provider=self.bsd, entity_type="team",
                external_id=str(501 + i),
                external_name=club.name, parent_external_id="55",
            )
        self.matches = []
        for i, other in enumerate(self.clubs[1:]):
            m = Match.objects.create(
                tournament=self.competition, season=self.season,
                home_team=self.clubs[0], away_team=other,
                start_timestamp=timezone.now() - timedelta(days=10 + i),
                status="finished", home_score=1, away_score=0,
            )
            self.matches.append(m)
            ProviderMatchLink.objects.create(
                provider=self.bsd, match=m, external_match_id=str(7001 + i),
                external_tournament_id="55",
                external_home_team_id="501",
                external_away_team_id=str(502 + i),
                source_kickoff=m.start_timestamp,
                is_safe=True, is_verified=True,
            )

    def test_preview_apply_and_reuse_verified_tournament_for_clubs(self):
        with patch("requests.sessions.Session.request",
                   side_effect=AssertionError("Network forbidden")):
            before, items = tournament_candidates()
            self.assertEqual(before.get("ready"), 1)
            self.assertEqual(items[0]["api_tournament_id"], "2001")
            self.source.refresh_from_db()
            self.assertFalse(self.source.is_verified)

            command = StringIO()
            call_command("reconcile_bsd_native_registry", stdout=command)
            self.assertIn("DB_WRITES=0", command.getvalue())
            self.assertIn("reason=no_canonical_player_model", command.getvalue())
            self.assertIn("ready=1", command.getvalue())
            self.source.refresh_from_db()
            self.assertFalse(self.source.is_verified)

            call_command("reconcile_bsd_native_registry", "--apply",
                         stdout=StringIO())
            self.source.refresh_from_db()
            self.assertTrue(self.source.is_verified)
            self.assertEqual(self.source.canonical_object_id, self.competition.pk)
            self.assertEqual(self.source.evidence["verified_rule"], RULE)
            self.assertEqual(
                verified_bsd_tournament_anchors(self.bsd),
                {"55": {self.competition.pk}},
            )
            for source_team in ProviderEntityLink.objects.filter(
                provider=self.bsd, entity_type="team",
            ):
                self.assertTrue(source_team.is_verified)
            self.assertEqual(ProviderMatchLink.objects.count(), 2)

            again, items = tournament_candidates()
            self.assertEqual(again.get("already_verified"), 1)
            self.assertEqual(items, [])

    def test_needs_two_distinct_verified_fixtures(self):
        ProviderMatchLink.objects.filter(match=self.matches[1]).update(
            is_verified=False,
        )
        result, items = tournament_candidates()
        self.assertEqual(result.get("insufficient_independent_fixtures"), 1)
        self.assertFalse(items)

    def test_verified_matches_must_point_to_one_canonical_tournament(self):
        other = Tournament.objects.create(name="Different Tournament")
        ProviderMatchLink.objects.filter(match=self.matches[1]).update(
            external_tournament_id="55",
        )
        self.matches[1].tournament = other
        self.matches[1].save(update_fields=["tournament"])
        counts, items = tournament_candidates()
        self.assertEqual(counts.get("conflicting_verified_fixture_tournaments"), 1)
        self.assertFalse(items)

    def test_country_conflict_blocks(self):
        self.source.evidence = {"country_code": "DE"}
        self.source.save(update_fields=["evidence"])
        counts, items = tournament_candidates()
        self.assertEqual(counts.get("country_conflict"), 1)
        self.assertFalse(items)

    def test_absent_api_tournament_id_never_creates_fake_bridge(self):
        ExternalTournamentId.objects.all().delete()
        counts, items = tournament_candidates()
        self.assertEqual(counts.get("missing_api_tournament_anchor"), 1)
        self.assertFalse(items)

    def test_two_bsd_tournaments_one_canonical_tournament_are_blocked(self):
        other = ProviderEntityLink.objects.create(
            provider=self.bsd, entity_type="tournament",
            external_id="56", evidence={"country_code": "JP"},
        )
        for i, match in enumerate(self.matches):
            ProviderMatchLink.objects.create(
                provider=self.bsd, match=match,
                external_match_id=str(8001 + i),
                external_tournament_id=other.external_id,
                is_safe=True, is_verified=True,
            )
        counts, items = tournament_candidates()
        self.assertEqual(counts.get("reverse_candidate_collision"), 2)
        self.assertFalse(items)

    def test_preserve_existing_foreign_claim(self):
        foreign = Tournament.objects.create(name="Claimed League")
        self.source.canonical_content_type = (
            ContentType.objects.get_for_model(Tournament)
        )
        self.source.canonical_object_id = foreign.pk
        self.source.save()
        counts, items = tournament_candidates()
        self.assertEqual(counts.get("existing_canonical_conflict"), 1)
        self.assertFalse(items)

    def test_recheck_stale_country_before_apply(self):
        _, items = tournament_candidates()
        self.source.evidence = {"country_code": "DE"}
        self.source.save(update_fields=["evidence"])
        result = apply_tournament_candidates(items)
        self.assertEqual(result.get("linked", 0), 0)
        self.source.refresh_from_db()
        self.assertFalse(self.source.is_verified)

    def test_invalid_pagination_does_not_write(self):
        with self.assertRaises(ValueError):
            tournament_candidates(after_id=-1)
        with self.assertRaises(ValueError):
            tournament_candidates(limit=5001)
        self.assertEqual(
            ProviderEntityLink.objects.filter(
                provider=self.bsd, entity_type="tournament",
                is_verified=True,
            ).count(), 0,
        )
