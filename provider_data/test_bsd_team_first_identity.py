"""BSD team-first cross-provider identity: source proofs, conflict gates, HTTP=0."""
from io import StringIO
from unittest.mock import patch

from django.contrib.contenttypes.models import ContentType
from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from football.models import ExternalTeamId, Match, Season, Team, Tournament
from provider_data.archive_models import (
    ProviderArchiveEntityObservation, ProviderArchiveReceipt,
    ProviderArchiveTask,
)
from provider_data.management.commands.resolve_bsd_global_identity import (
    verified_bsd_team_anchors,
)
from provider_data.models import Provider, ProviderEntityLink, ProviderMatchLink
from provider_data.services.bsd_team_first_identity import (
    apply_team_first, team_first_candidates,
)


class BSDTeamFirstIdentityTests(TestCase):
    def setUp(self):
        self.bsd = Provider.objects.create(
            slug="bsd_football", name="BSD",
        )
        self.api = Provider.objects.create(
            slug="api_football", name="API-Football",
        )
        self.club = Team.objects.create(
            name="Verified Town FC", country_code="GB",
        )
        ExternalTeamId.objects.create(
            provider="api_football", external_id="8901", team=self.club,
        )
        self.bsd_league = ProviderEntityLink.objects.create(
            provider=self.bsd, entity_type="tournament",
            external_id="77", external_name="National League",
            evidence={"country_code": "GB"},
        )
        self.source = ProviderEntityLink.objects.create(
            provider=self.bsd, entity_type="team",
            external_id="5001", external_name="Verified Town FC",
            parent_external_id="77",
        )

    def candidates(self):
        return team_first_candidates(limit=5000)

    def test_preview_apply_and_global_resolver_team_anchor(self):
        with patch("requests.sessions.Session.request",
                   side_effect=AssertionError("No provider HTTP")):
            output = StringIO()
            call_command("resolve_bsd_team_first", stdout=output)
            self.assertIn("ready=1", output.getvalue())
            self.assertIn("DB_WRITES=0", output.getvalue())
            self.source.refresh_from_db()
            self.assertFalse(self.source.is_verified)

            output = StringIO()
            call_command("resolve_bsd_team_first", "--apply", stdout=output)
            self.assertIn("linked=1", output.getvalue())
            self.assertIn("HTTP_TO_PROVIDERS=0", output.getvalue())

            self.source.refresh_from_db()
            self.assertTrue(self.source.is_verified)
            self.assertEqual(self.source.decision, "accepted")
            self.assertEqual(self.source.canonical_object_id, self.club.pk)
            self.assertEqual(
                self.source.evidence["api_football_team_id"], "8901",
            )
            self.assertEqual(
                verified_bsd_team_anchors(self.bsd), {"5001": {self.club.pk}},
            )

            out = StringIO()
            call_command("resolve_bsd_team_first", "--apply", stdout=out)
            self.assertNotIn("linked=1", out.getvalue())
            self.assertIn("already_verified=1", out.getvalue())

    def test_duplicate_bsd_name_is_not_auto_linked(self):
        ProviderEntityLink.objects.create(
            provider=self.bsd, entity_type="team",
            external_id="5002", external_name="Verified Town FC",
            parent_external_id="77",
        )
        counts, proposals = self.candidates()
        self.assertEqual(counts.get("ready", 0), 0)
        self.assertEqual(counts.get("duplicate_bsd_name"), 2)
        self.assertEqual(proposals, [])

    def test_ambiguous_api_name_is_not_auto_linked(self):
        other = Team.objects.create(
            name="Verified Town FC", country_code="GB",
        )
        ExternalTeamId.objects.create(
            provider="api_football", external_id="8902", team=other,
        )
        counts, proposals = self.candidates()
        self.assertEqual(counts.get("ambiguous_api_name"), 1)
        self.assertEqual(proposals, [])

    def test_country_mismatch_cannot_be_overridden_by_name(self):
        self.club.country_code = "DE"
        self.club.save(update_fields=("country_code",))
        counts, proposals = self.candidates()
        self.assertEqual(counts.get("country_conflict"), 1)
        self.assertEqual(proposals, [])

    def source_native_team(self, *, native_id=8901, source_name="Official Club",
                           source_country="England"):
        task = ProviderArchiveTask.objects.create(
            provider=self.api, request_hash="a" * 64,
            endpoint="/teams", params={"id": native_id},
            resource_kind="team", resource_id=str(native_id),
        )
        receipt = ProviderArchiveReceipt.objects.create(
            provider=self.api, task=task, endpoint="/teams",
            params={"id": native_id}, http_status=200,
            raw_sha256="b" * 64,
        )
        return ProviderArchiveEntityObservation.objects.create(
            provider=self.api, receipt=receipt, entity_type="team",
            external_id=str(native_id), source_pointer="/response/0",
            observed_at=timezone.now(),
            data={"team": {
                "id": native_id, "name": source_name,
                "country": source_country,
            }},
        )

    def test_official_api_name_and_country_recover_real_candidate(self):
        # Localized/canonical name and missing canonical country were
        # exactly what made the first 5000-team PR193 preview ready=0.
        self.club.name = "Translated Canonical Name"
        self.club.country_code = ""
        self.club.save(update_fields=("name", "country_code"))
        self.source.external_name = "Official Club"
        self.source.save(update_fields=("external_name",))
        self.bsd_league.evidence = {"country": "England"}
        self.bsd_league.save(update_fields=("evidence",))
        self.source_native_team()
        with patch("requests.sessions.Session.request",
                   side_effect=AssertionError("No provider network")):
            counts, proposals = self.candidates()
            self.assertEqual(counts.get("ready"), 1)
            self.assertEqual(proposals[0]["country"], "england")
            result = apply_team_first(proposals)
            self.assertEqual(result["linked"], 1)
            self.source.refresh_from_db()
            self.assertTrue(self.source.is_verified)
            self.assertEqual(self.source.evidence["api_football_team_id"], "8901")

    def test_wrong_native_team_id_never_injects_alias_or_country(self):
        self.club.name = "Translated Canonical Name"
        self.club.country_code = ""
        self.club.save(update_fields=("name", "country_code"))
        self.source.external_name = "Official Club"
        self.source.save(update_fields=("external_name",))
        self.bsd_league.evidence = {"country": "England"}
        self.bsd_league.save(update_fields=("evidence",))
        self.source_native_team(native_id=8901, source_name="Official Club")
        obs = ProviderArchiveEntityObservation.objects.get(
            provider=self.api, external_id="8901",
        )
        obs.data["team"]["id"] = 9988
        obs.save(update_fields=("data",))
        counts, proposals = self.candidates()
        self.assertEqual(counts.get("ready", 0), 0)
        self.assertEqual(counts["no_exact_api_name"], 1)
        self.assertFalse(proposals)

    def test_different_bsd_native_aliases_same_api_team_remain_unresolved(self):
        # One canonical club may have a different display name from its
        # saved official API-Football name. TWO BSD IDs must not each claim it.
        self.source_native_team(
            native_id=8901, source_name="Second Native Alias",
            source_country="England",
        )
        ProviderEntityLink.objects.create(
            provider=self.bsd, entity_type="team",
            external_id="5002", external_name="Second Native Alias",
            parent_external_id="77",
        )
        counts, proposals = self.candidates()
        self.assertEqual(counts.get("duplicate_target_mapping"), 2)
        self.assertEqual(proposals, [])

    def test_native_api_country_conflict_blocks_even_matching_name(self):
        self.club.country_code = ""
        self.club.save(update_fields=("country_code",))
        self.bsd_league.evidence = {"country": "England"}
        self.bsd_league.save(update_fields=("evidence",))
        self.source_native_team(
            native_id=8901, source_name=self.club.name,
            source_country="Germany",
        )
        counts, proposals = self.candidates()
        self.assertEqual(counts.get("country_conflict"), 1)
        self.assertEqual(proposals, [])

    def test_unconfirmed_country_is_not_proof(self):
        self.bsd_league.evidence = {}
        self.bsd_league.save(update_fields=("evidence",))
        counts, proposals = self.candidates()
        self.assertEqual(
            counts.get("insufficient_country_or_league_proof"), 1,
        )
        self.assertEqual(proposals, [])

    def test_verified_league_participation_is_alternative_proof(self):
        self.bsd_league.evidence = {}
        tourney = Tournament.objects.create(name="Official Domestic League")
        season = Season.objects.create(
            name="2026", tournament=tourney,
        )
        opponent = Team.objects.create(name="Rival", country_code="GB")
        Match.objects.create(
            home_team=self.club, away_team=opponent,
            tournament=tourney, season=season,
            start_timestamp=timezone.now(),
        )
        self.bsd_league.is_verified = True
        self.bsd_league.decision = "accepted"
        self.bsd_league.canonical_content_type = (
            ContentType.objects.get_for_model(Tournament)
        )
        self.bsd_league.canonical_object_id = tourney.pk
        self.bsd_league.save()
        stats, proposals = self.candidates()
        self.assertEqual(stats.get("ready"), 1)
        self.assertEqual(
            proposals[0]["canonical_tournament_id"], tourney.pk,
        )

    def test_youth_tournament_not_equated_with_senior_team(self):
        self.bsd_league.external_name = "Under 19 National League"
        self.bsd_league.save(update_fields=("external_name",))
        counts, proposals = self.candidates()
        self.assertEqual(counts.get("team_category_conflict"), 1)
        self.assertEqual(proposals, [])

    def test_reserve_or_b_team_cannot_be_canonical_senior_club(self):
        self.source.external_name = "Verified Town FC II"
        self.source.save(update_fields=("external_name",))
        # Native API name may mention a reserve team, but the canonical
        # target is a senior side with the same country and base name.
        self.source_native_team(
            native_id=8901, source_name="Verified Town FC II",
            source_country="GB",
        )
        counts, proposals = self.candidates()
        self.assertEqual(counts.get("team_category_conflict"), 1)
        self.assertEqual(proposals, [])

    def test_verified_fixture_contradiction_rejects_team_candidate(self):
        other = Team.objects.create(name="Conflicting Club", country_code="GB")
        tourney = Tournament.objects.create(name="Match League")
        season = Season.objects.create(name="2026", tournament=tourney)
        m = Match.objects.create(
            home_team=other, away_team=self.club, tournament=tourney,
            season=season, start_timestamp=timezone.now(),
        )
        ProviderMatchLink.objects.create(
            provider=self.bsd, match=m, external_match_id="444",
            external_home_team_id="5001", external_away_team_id="9999",
            is_safe=True, is_verified=True,
        )
        counts, proposals = self.candidates()
        self.assertEqual(counts.get("verified_fixture_conflict"), 1)
        self.assertEqual(proposals, [])

    def test_manual_rejection_is_never_auto_reopened(self):
        self.source.decision = "rejected"
        self.source.save(update_fields=("decision",))
        counts, proposals = self.candidates()
        self.assertEqual(counts.get("manual_or_ambiguous_block"), 1)
        self.assertEqual(proposals, [])
        self.assertEqual(apply_team_first(proposals).get("linked", 0), 0)
        self.source.refresh_from_db()
        self.assertEqual(self.source.decision, "rejected")

    def test_unverified_existing_claim_is_not_overwritten(self):
        other = Team.objects.create(name="Legacy Claimed Club")
        self.source.canonical_content_type = ContentType.objects.get_for_model(Team)
        self.source.canonical_object_id = other.pk
        self.source.save()
        counts, proposals = self.candidates()
        self.assertEqual(counts.get("existing_identity_conflict"), 1)
        self.assertEqual(proposals, [])

    def test_api_fingerprint_required_to_seed_match_resolver(self):
        self.source.canonical_content_type = ContentType.objects.get_for_model(Team)
        self.source.canonical_object_id = self.club.pk
        self.source.decision = "accepted"
        self.source.is_verified = True
        self.source.save()
        self.assertEqual(
            verified_bsd_team_anchors(self.bsd), {"5001": {self.club.pk}},
        )
        ExternalTeamId.objects.filter(
            provider="api_football", team=self.club,
        ).delete()
        self.assertEqual(verified_bsd_team_anchors(self.bsd), {})

    def test_apply_stale_candidate_does_not_promote_changed_country(self):
        stats, rows = self.candidates()
        self.assertEqual(stats.get("ready"), 1)
        self.club.country_code = "DE"
        self.club.save(update_fields=("country_code",))
        result = apply_team_first(rows)
        self.assertEqual(result.get("linked", 0), 0)
        self.source.refresh_from_db()
        self.assertFalse(self.source.is_verified)

    def test_invalid_pagination_rejected(self):
        with self.assertRaises(ValueError):
            team_first_candidates(after_id=-1)
        with self.assertRaises(ValueError):
            team_first_candidates(limit=5001)
