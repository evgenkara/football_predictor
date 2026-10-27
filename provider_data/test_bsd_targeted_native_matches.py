"""One bounded offline acceptance gate for native-ID BSD match matching."""
from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.contrib.contenttypes.models import ContentType
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from django.utils import timezone

from football.models import ExternalTeamId, ExternalTournamentId, Match, Season, Team, Tournament
from provider_data.management.commands.reconcile_bsd_native_matches import run_page
from provider_data.models import Provider, ProviderEntityLink, ProviderMatchLink


class BSDTargetedNativeMatchTests(TestCase):
    def setUp(self):
        self.at = timezone.now().replace(microsecond=0)
        self.bsd = Provider.objects.create(slug="bsd_football", name="BSD")
        self.league = Tournament.objects.create(
            name="API League", country_code="JP",
        )
        ExternalTournamentId.objects.create(
            tournament=self.league, provider="api_football", external_id="2001",
        )
        self.season = Season.objects.create(tournament=self.league, name="2026")
        self.home = Team.objects.create(name="API Native Home")
        self.away = Team.objects.create(name="API Native Away")
        tct = ContentType.objects.get_for_model(Team)
        for source_id, team, api_id in (
            ("501", self.home, "1001"), ("502", self.away, "1002"),
        ):
            ExternalTeamId.objects.create(
                provider="api_football", external_id=api_id, team=team,
            )
            ProviderEntityLink.objects.create(
                provider=self.bsd, entity_type="team",
                external_id=source_id, external_name="Untranslated " + source_id,
                canonical_content_type=tct, canonical_object_id=team.pk,
                is_verified=True, decision="accepted",
            )
        ProviderEntityLink.objects.create(
            provider=self.bsd, entity_type="tournament",
            external_id="88", external_name="Untranslated League",
            canonical_content_type=ContentType.objects.get_for_model(Tournament),
            canonical_object_id=self.league.pk,
            is_verified=True, decision="accepted",
        )
        self.match = Match.objects.create(
            tournament=self.league, season=self.season,
            home_team=self.home, away_team=self.away,
            start_timestamp=self.at, status="finished",
            home_score=3, away_score=1,
        )
        self.evidence = {
            "home_team_id": "501", "away_team_id": "502",
            "league_id": "88", "kickoff": self.at.isoformat(),
            "home_name": "Different language home",
            "away_name": "Different language away",
            "status": "notstarted",
            "home_score": 0, "away_score": 0,
        }
        self.event = ProviderEntityLink.objects.create(
            provider=self.bsd, entity_type="match",
            external_id="7001", evidence=dict(self.evidence),
        )

    def test_preview_is_read_only_then_apply_without_spool_or_http(self):
        with patch("requests.sessions.Session.request",
                   side_effect=AssertionError("HTTP forbidden")):
            preview = run_page(limit=100)
            self.assertEqual(preview.get("ready"), 1)
            self.assertEqual(ProviderMatchLink.objects.count(), 0)
            applied = run_page(limit=100, apply=True, expected_ready=1)
            self.assertEqual(applied.get("linked"), 1)
        link = ProviderMatchLink.objects.get()
        self.assertEqual(link.external_match_id, "7001")
        self.assertEqual(link.match_id, self.match.id)
        self.assertTrue(link.is_verified)
        self.assertIsNone(link.source_home_score)
        self.assertIsNone(link.source_away_score)
        self.assertFalse(link.evidence["model_eligible"])
        self.assertEqual(link.evidence["score_confirmation"], "not_confirmed")
        self.assertEqual(run_page(limit=100).get("ready", 0), 0)

    def test_cli_preview_and_nonzero_guard(self):
        output = StringIO()
        call_command("reconcile_bsd_native_matches", "--limit", "1",
                     stdout=output)
        self.assertIn("ready=1", output.getvalue())
        self.assertIn("DB_WRITES=0", output.getvalue())
        with self.assertRaises(CommandError):
            call_command("reconcile_bsd_native_matches", "--apply",
                         "--expected-ready", "2", stdout=StringIO())
        self.assertEqual(ProviderMatchLink.objects.count(), 0)
        with self.assertRaises(CommandError):
            call_command("reconcile_bsd_native_matches", "--apply",
                         stdout=StringIO())

    def test_requires_two_verified_native_clubs(self):
        ProviderEntityLink.objects.filter(
            provider=self.bsd, entity_type="team", external_id="502",
        ).update(is_verified=False)
        self.assertEqual(run_page().get("ready", 0), 0)

    def test_requires_verified_native_tournament(self):
        ProviderEntityLink.objects.filter(
            provider=self.bsd, entity_type="tournament", external_id="88",
        ).update(is_verified=False)
        result = run_page()
        self.assertEqual(result.get("unverified_tournament"), 1)
        self.assertEqual(result.get("ready", 0), 0)

    def test_wrong_verified_tournament_is_rejected(self):
        other = Tournament.objects.create(name="Wrong league")
        ProviderEntityLink.objects.filter(
            provider=self.bsd, entity_type="tournament", external_id="88",
        ).update(canonical_object_id=other.pk)
        # A wrong claim without an API tournament anchor is not trusted.
        self.assertEqual(run_page().get("ready", 0), 0)

    def test_outside_five_minute_window(self):
        self.event.evidence["kickoff"] = (
            self.at + timedelta(minutes=6)
        ).isoformat()
        self.event.save(update_fields=["evidence"])
        self.assertEqual(run_page().get("ready", 0), 0)

    def test_ambiguous_canonical_fixture_rejected(self):
        Match.objects.create(
            tournament=self.league, season=self.season,
            home_team=self.home, away_team=self.away,
            start_timestamp=self.at + timedelta(seconds=30),
        )
        self.assertEqual(run_page().get("ambiguous_canonical_pair"), 1)
        self.assertEqual(run_page().get("ready", 0), 0)

    def test_cross_page_bsd_fixture_collision_rejected(self):
        ProviderEntityLink.objects.create(
            provider=self.bsd, entity_type="match", external_id="7002",
            evidence={**self.evidence, "kickoff": (
                self.at + timedelta(seconds=30)
            ).isoformat()},
        )
        result = run_page(after_id=0, limit=1)
        self.assertEqual(result.get("scanned"), 1)
        self.assertEqual(result.get("next_after_id"), self.event.pk)
        self.assertEqual(result.get("source_or_target_collision"), 1)
        self.assertEqual(result.get("ready", 0), 0)
        self.assertEqual(ProviderMatchLink.objects.count(), 0)

    def test_explicit_final_score_conflict_rejected(self):
        self.event.evidence.update({
            "status": "finished", "home_score": 2, "away_score": 1,
        })
        self.event.save(update_fields=["evidence"])
        self.assertEqual(run_page().get("ready", 0), 0)
        self.assertFalse(ProviderMatchLink.objects.exists())

    def test_page_bounded_and_old_history_skipped(self):
        self.event.evidence["kickoff"] = "1973-01-01T12:00:00+00:00"
        self.event.save(update_fields=["evidence"])
        result = run_page(limit=1)
        self.assertEqual(result.get("scanned"), 1)
        self.assertEqual(result.get("outside_canonical_range"), 1)
        self.assertEqual(result.get("ready", 0), 0)

    def test_swapped_team_sides_never_link(self):
        self.event.evidence.update({
            "home_team_id": "502", "away_team_id": "501",
        })
        self.event.save(update_fields=["evidence"])
        self.assertEqual(run_page().get("ready", 0), 0)

    def test_eligible_only_scans_only_confirmed_native_id_triples(self):
        ProviderEntityLink.objects.create(
            provider=self.bsd, entity_type="match", external_id="7002",
            evidence={
                **self.evidence, "home_team_id": "999",
            },
        )
        ProviderEntityLink.objects.create(
            provider=self.bsd, entity_type="match", external_id="7003",
            # Ineligible by tournament, and a different kickoff:
            # do not accidentally test the independent source collision gate.
            evidence={
                **self.evidence, "league_id": "999",
                "kickoff": (self.at + timedelta(days=1)).isoformat(),
            },
        )
        with patch("requests.sessions.Session.request",
                   side_effect=AssertionError("HTTP forbidden")):
            result = run_page(limit=5000, eligible_only=True)
        self.assertEqual(result.get("scanned"), 1)
        self.assertEqual(result.get("ready"), 1)
        self.assertEqual(result.get("eligible_only"), 1)
        self.assertEqual(
            run_page(after_id=self.event.pk, eligible_only=True).get("scanned"),
            0,
        )

    def test_eligible_only_supports_numeric_json_native_ids(self):
        self.event.evidence.update({
            "home_team_id": 501, "away_team_id": 502, "league_id": 88,
        })
        self.event.save(update_fields=["evidence"])
        with patch("requests.sessions.Session.request",
                   side_effect=AssertionError("HTTP forbidden")):
            preview = run_page(eligible_only=True)
            self.assertEqual(preview.get("ready"), 1)
            result = run_page(
                eligible_only=True, apply=True, expected_ready=1,
            )
        self.assertEqual(result.get("linked"), 1)
        self.assertEqual(ProviderMatchLink.objects.count(), 1)

    def test_unclaimed_only_avoids_legacy_and_unsafe_claims(self):
        ProviderMatchLink.objects.create(
            provider=self.bsd, match=self.match,
            external_match_id="7001", is_safe=False, is_verified=False,
        )
        self.assertEqual(run_page(
            eligible_only=True, unclaimed_only=True,
        ).get("scanned"), 0)
        self.assertEqual(run_page(
            eligible_only=True, unclaimed_only=False,
        ).get("already_claimed_bsd_event"), 1)
        link = ProviderMatchLink.objects.get()
        self.assertFalse(link.is_safe)
        self.assertFalse(link.is_verified)

    def test_unclaimed_only_filtered_cursor_and_apply(self):
        old_event = self.event
        ProviderMatchLink.objects.create(
            provider=self.bsd, match=self.match,
            external_match_id=old_event.external_id,
            is_safe=False, is_verified=False,
        )
        new_kickoff = self.at + timedelta(days=1)
        second = Match.objects.create(
            tournament=self.league, season=self.season,
            home_team=self.home, away_team=self.away,
            start_timestamp=new_kickoff, status="scheduled",
        )
        fresh = ProviderEntityLink.objects.create(
            provider=self.bsd, entity_type="match", external_id="7002",
            evidence={
                **self.evidence,
                "kickoff": new_kickoff.isoformat(),
                "home_score": None, "away_score": None,
            },
        )
        with patch("requests.sessions.Session.request",
                   side_effect=AssertionError("HTTP forbidden")):
            preview = run_page(
                limit=1, eligible_only=True, unclaimed_only=True,
            )
            self.assertEqual(preview["scanned"], 1)
            self.assertEqual(preview["next_after_id"], fresh.pk)
            self.assertEqual(preview["ready"], 1)
            applied = run_page(
                limit=1, eligible_only=True, unclaimed_only=True,
                apply=True, expected_ready=1,
            )
        self.assertEqual(applied.get("linked"), 1)
        self.assertTrue(ProviderMatchLink.objects.get(match=second).is_verified)
        self.assertFalse(ProviderMatchLink.objects.get(
            external_match_id=old_event.external_id,
        ).is_verified)

    def test_input_bounds(self):
        for options in ({"after_id": -1}, {"limit": 0},
                        {"limit": 5001}, {"apply": True}):
            with self.assertRaises(ValueError):
                run_page(**options)
