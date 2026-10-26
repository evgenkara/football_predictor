"""BSD strong two-club match identity import is source-proven and fail-closed."""
import json
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.contenttypes.models import ContentType
from django.test import TestCase
from django.utils import timezone

from football.models import ExternalTeamId, Match, Season, Team, Tournament
from provider_data.management.commands.import_bsd_verified_team_pair_matches import (
    import_verified_pairs,
)
from provider_data.models import Provider, ProviderEntityLink, ProviderMatchLink


class VerifiedBSDMatchPairApplyTests(TestCase):
    def setUp(self):
        self.at = timezone.now().replace(microsecond=0)
        self.bsd = Provider.objects.create(slug="bsd_football", name="BSD")
        self.h = Team.objects.create(name="API Home FC", country_code="JP")
        self.a = Team.objects.create(name="API Away FC", country_code="JP")
        ExternalTeamId.objects.create(
            team=self.h, provider="api_football", external_id="1001",
        )
        ExternalTeamId.objects.create(
            team=self.a, provider="api_football", external_id="1002",
        )
        ct = ContentType.objects.get_for_model(Team)
        for native_id, club in (("501", self.h), ("502", self.a)):
            ProviderEntityLink.objects.create(
                provider=self.bsd, entity_type="team",
                external_id=native_id, external_name="Different " + native_id,
                decision="accepted", is_verified=True,
                canonical_content_type=ct, canonical_object_id=club.pk,
                evidence={"verified_rule": "bsd_api_team_name_country_unique_v1"},
            )
        self.league = Tournament.objects.create(name="Native League")
        season = Season.objects.create(tournament=self.league, name="2026")
        self.match = Match.objects.create(
            home_team=self.h, away_team=self.a,
            tournament=self.league, season=season,
            start_timestamp=self.at, status="finished",
            home_score=3, away_score=1,
        )
        self.native = ProviderEntityLink.objects.create(
            provider=self.bsd, entity_type="match", external_id="7001",
            evidence={
                "kickoff": self.at.isoformat(),
                "home_team_id": "501", "away_team_id": "502",
                "home_name": "Source-JP Home",
                "away_name": "Source-JP Away",
                "league_id": "88", "home_score": 3, "away_score": 1,
            },
        )
        self.item = {
            "external_match_id": "7001",
            "canonical_match_id": self.match.pk,
            "external_home_team_id": "501", "external_away_team_id": "502",
            "external_tournament_id": "88",
            "source_kickoff": self.at.isoformat(),
            "canonical_home_team_id": self.h.pk,
            "canonical_away_team_id": self.a.pk,
            "source_home_score": 3, "source_away_score": 1,
            "team_pair_verified": True,
            "id_hits": 2, "kickoff_delta_seconds": 0,
            "score_match": True,
        }

    def run_import(self, *, rows=None, apply=False):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp) / "pass_01"
            folder.mkdir()
            path = folder / "accepted.jsonl"
            path.write_text(
                "".join(json.dumps(x) + "\n" for x in
                        (rows if rows is not None else [self.item])),
                encoding="utf-8",
            )
            with patch("requests.sessions.Session.request",
                       side_effect=AssertionError("No HTTP")):
                return import_verified_pairs(tmp, apply=apply)

    def test_preview_then_verified_apply_and_idempotent(self):
        counts = self.run_import()
        self.assertEqual(counts["ready"], 1)
        self.assertEqual(ProviderMatchLink.objects.count(), 0)
        counts = self.run_import(apply=True)
        self.assertEqual(counts["inserted_verified"], 1)
        link = ProviderMatchLink.objects.get()
        self.assertTrue(link.is_safe)
        self.assertTrue(link.is_verified)
        self.assertEqual(link.match_id, self.match.pk)
        self.assertEqual(
            link.evidence["verified_rule"],
            "bsd_api_native_two_teams_kickoff_v2",
        )
        self.assertIs(link.evidence["model_eligible"], False)
        again = self.run_import(apply=True)
        self.assertEqual(again["already_claimed_bsd_event"], 1)
        self.assertEqual(ProviderMatchLink.objects.count(), 1)

    def test_legacy_fuzzy_candidate_never_imported(self):
        rows = [{**self.item, "team_pair_verified": False}]
        result = self.run_import(rows=rows, apply=True)
        self.assertEqual(result["legacy_unverified_skipped"], 1)
        self.assertEqual(ProviderMatchLink.objects.count(), 0)

    def test_missing_final_score_does_not_block_verified_fixture_identity(self):
        self.match.status = "scheduled"
        self.match.home_score = None
        self.match.away_score = None
        self.match.save(update_fields=["status", "home_score", "away_score"])
        self.native.evidence.update({
            "status": "notstarted", "home_score": None, "away_score": None,
        })
        self.native.save(update_fields=["evidence"])
        item = {
            **self.item, "score_match": None,
            "source_home_score": None, "source_away_score": None,
        }
        result = self.run_import(rows=[item], apply=True)
        self.assertEqual(result["inserted_verified"], 1)
        link = ProviderMatchLink.objects.get()
        self.assertIsNone(link.source_home_score)
        self.assertIsNone(link.source_away_score)
        self.assertEqual(link.evidence["score_confirmation"], "not_confirmed")
        self.assertTrue(link.is_verified)

    def test_finished_canonical_stale_bsd_notstarted_snapshot_imports(self):
        # Production evidence: 113 strong-pair proposals had BSD notstarted
        # and null score, but canonical match already finished.
        self.native.evidence.update({
            "status": "notstarted", "home_score": None, "away_score": None,
        })
        self.native.save(update_fields=["evidence"])
        item = {
            **self.item, "source_home_score": None,
            "source_away_score": None, "score_match": None,
        }
        result = self.run_import(rows=[item], apply=True)
        self.assertEqual(result["inserted_verified"], 1)
        link = ProviderMatchLink.objects.get()
        self.assertEqual(link.match.status, "finished")
        self.assertIsNone(link.source_home_score)
        self.assertIsNone(link.source_away_score)
        self.assertEqual(link.evidence["score_confirmation"], "not_confirmed")
        self.assertTrue(link.is_verified)

    def test_live_canonical_with_no_final_score_is_identity_eligible(self):
        self.match.status = "live"
        self.match.home_score = 1
        self.match.away_score = 0
        self.match.save(update_fields=["status", "home_score", "away_score"])
        self.native.evidence.update({
            "status": "notstarted", "home_score": None, "away_score": None,
        })
        self.native.save(update_fields=["evidence"])
        item = {
            **self.item, "score_match": None,
            "source_home_score": None, "source_away_score": None,
        }
        result = self.run_import(rows=[item], apply=True)
        self.assertEqual(result["inserted_verified"], 1)
        self.assertFalse(ProviderMatchLink.objects.get().evidence["model_eligible"])

    def test_changed_source_score_and_spoofed_preview_rejected(self):
        source = self.native.evidence
        source["home_score"] = 2
        self.native.evidence = source
        self.native.save(update_fields=["evidence"])
        result = self.run_import(apply=True)
        self.assertEqual(result["source_score_changed"], 1)
        self.assertFalse(ProviderMatchLink.objects.exists())

    def test_explicit_source_final_score_conflict_is_blocked(self):
        self.native.evidence["status"] = "finished"
        self.native.evidence["home_score"] = 2
        self.native.save(update_fields=["evidence"])
        item = {**self.item, "source_home_score": 2, "score_match": None}
        result = self.run_import(rows=[item], apply=True)
        self.assertEqual(result["final_score_conflict"], 1)
        self.assertFalse(ProviderMatchLink.objects.exists())

    def test_notstarted_zero_scores_never_become_final_result(self):
        # The BSD catalog can be stale at kickoff while API-Football
        # already shows the finished result. Never publish false 0:0.
        self.native.evidence.update({
            "status": "notstarted", "home_score": 0, "away_score": 0,
        })
        self.native.save(update_fields=["evidence"])
        item = {
            **self.item, "source_home_score": 0, "source_away_score": 0,
            "score_match": None,
        }
        result = self.run_import(rows=[item], apply=True)
        self.assertEqual(result["inserted_verified"], 1)
        link = ProviderMatchLink.objects.get()
        self.assertIsNone(link.source_home_score)
        self.assertIsNone(link.source_away_score)
        self.assertEqual(link.evidence["bsd_status_at_link"], "notstarted")
        self.assertEqual(link.evidence["score_confirmation"], "not_confirmed")

    def test_two_confirmed_final_scores_retain_native_provenance(self):
        self.native.evidence["status"] = "finished"
        self.native.save(update_fields=["evidence"])
        result = self.run_import(apply=True)
        self.assertEqual(result["inserted_verified"], 1)
        link = ProviderMatchLink.objects.get()
        self.assertEqual((link.source_home_score, link.source_away_score), (3, 1))
        self.assertEqual(link.evidence["score_confirmation"], "confirmed_final")

    def test_wrong_verified_team_id_is_blocked(self):
        ProviderEntityLink.objects.filter(
            provider=self.bsd, entity_type="team",
            external_id="502",
        ).update(is_verified=False)
        result = self.run_import(apply=True)
        self.assertEqual(result["team_anchor_conflict"], 1)
        self.assertFalse(ProviderMatchLink.objects.exists())

    def test_kickoff_changed_after_preview_cannot_apply(self):
        self.native.evidence["kickoff"] = (
            self.at + timedelta(minutes=10)).isoformat()
        self.native.save(update_fields=["evidence"])
        result = self.run_import(apply=True)
        self.assertEqual(result["source_kickoff_changed"], 1)
        self.assertFalse(ProviderMatchLink.objects.exists())

    def test_match_collisions_and_proposal_duplicates_rejected(self):
        first = dict(self.item)
        second = {**self.item, "external_match_id": "7002"}
        self.native.external_id = "7002"
        self.native.pk = None
        self.native.save()
        result = self.run_import(rows=[first, second], apply=True)
        self.assertEqual(result["global_collision"], 2)
        self.assertFalse(ProviderMatchLink.objects.exists())

    def test_two_canonical_same_pair_in_five_minutes_is_ambiguous(self):
        Match.objects.create(
            home_team=self.h, away_team=self.a,
            tournament=self.league, season=self.match.season,
            start_timestamp=self.at + timedelta(seconds=60),
            status="finished", home_score=3, away_score=1,
        )
        result = self.run_import(apply=True)
        self.assertEqual(result["ambiguous_canonical_fixture"], 1)
        self.assertFalse(ProviderMatchLink.objects.exists())

    def test_verified_tournament_conflict_rejected(self):
        different = Tournament.objects.create(name="Different League")
        ProviderEntityLink.objects.create(
            provider=self.bsd, entity_type="tournament",
            external_id="88", decision="accepted", is_verified=True,
            canonical_content_type=ContentType.objects.get_for_model(Tournament),
            canonical_object_id=different.pk,
        )
        result = self.run_import(apply=True)
        self.assertEqual(result["verified_league_conflict"], 1)
        self.assertFalse(ProviderMatchLink.objects.exists())

    def test_existing_safe_or_unverified_claim_never_replaced(self):
        ProviderMatchLink.objects.create(
            provider=self.bsd, match=self.match,
            external_match_id="7001", is_safe=False, is_verified=False,
        )
        result = self.run_import(apply=True)
        self.assertEqual(result["already_claimed_bsd_event"], 1)
        self.assertEqual(ProviderMatchLink.objects.count(), 1)

    def test_different_source_home_away_names_do_not_block_native_proof(self):
        self.native.evidence["home_name"] = "XYZ Unrelated Language"
        self.native.evidence["away_name"] = "ABC Unrelated Language"
        self.native.save(update_fields=["evidence"])
        result = self.run_import(apply=True)
        self.assertEqual(result["inserted_verified"], 1)
