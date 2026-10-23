"""M1: offline confirmation of BSD archived fixture identities, fail closed."""
import gzip
import hashlib
import json
from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from football.models import Match, Season, Team, Tournament
from provider_data.archive_models import ProviderArchiveReceipt, ProviderArchiveTask
from provider_data.management.commands.verify_bsd_saved_identity import verify_saved_bsd
from provider_data.models import Provider, ProviderMatchLink


class BSDArchivedStrictIdentityTests(TestCase):
    def setUp(self):
        self.now = timezone.now().replace(microsecond=0)
        self.provider = Provider.objects.create(
            slug="bsd_football", name="BSD", is_enabled=True,
        )
        self.league = Tournament.objects.create(name="Verified Archive Cup")
        self.season = Season.objects.create(tournament=self.league, name="2026")
        self.home = Team.objects.create(name="Strict Home")
        self.away = Team.objects.create(name="Strict Away")
        self.match = Match.objects.create(
            tournament=self.league, season=self.season,
            home_team=self.home, away_team=self.away,
            start_timestamp=self.now - timedelta(days=9),
            status="finished", home_score=2, away_score=1,
        )
        self.link = ProviderMatchLink.objects.create(
            provider=self.provider, match=self.match,
            external_match_id="445566",
            external_home_team_id="101", external_away_team_id="102",
            external_home_name="Strict Home", external_away_name="Strict Away",
            source_kickoff=self.match.start_timestamp,
            source_home_score=2, source_away_score=1,
            is_safe=True, is_verified=False,
        )

    def archived(self, suffix="stats", *, minutes_after=180):
        endpoint = f"/events/{self.link.external_match_id}/{suffix}/"
        raw = json.dumps({"stats": {"home": {}, "away": {}}}).encode()
        task = ProviderArchiveTask.objects.create(
            provider=self.provider, endpoint=endpoint,
            request_hash=hashlib.sha256(endpoint.encode()).hexdigest(),
        )
        return ProviderArchiveReceipt.objects.create(
            provider=self.provider, task=task, endpoint=endpoint,
            http_status=200, payload_json_valid=True,
            observed_at=self.match.start_timestamp
                        + timedelta(minutes=minutes_after),
            raw_body_gzip=gzip.compress(raw), raw_body_size=len(raw),
            raw_sha256=hashlib.sha256(raw).hexdigest(),
        )

    def test_archive_exact_proof_preview_apply_idempotent_without_http(self):
        self.archived()
        with patch("requests.sessions.Session.request",
                   side_effect=AssertionError("provider HTTP attempted")):
            out = StringIO()
            call_command("verify_bsd_saved_identity", stdout=out)
            self.assertIn("'ready': 1", out.getvalue())
            self.assertFalse(ProviderMatchLink.objects.get(pk=self.link.pk).is_verified)
            actual = verify_saved_bsd(apply=True, now=self.now)
        self.assertEqual(actual["verified_links"], 1)
        self.assertEqual(actual["http"], 0)
        self.assertEqual(actual["model_promotions"], 0)
        self.link.refresh_from_db()
        self.assertTrue(self.link.is_verified)
        self.assertTrue(self.link.evidence["verification_is_offline"])
        self.assertEqual(self.link.evidence["verified_rule"],
                         "bsd_exact_names_teams_kickoff_saved_archive_v1")
        self.assertEqual(verify_saved_bsd(apply=True).get("verified_links", 0), 0)

    def test_no_stored_details_no_promotion(self):
        self.assertEqual(verify_saved_bsd(apply=True).get("verified_links", 0), 0)
        self.link.refresh_from_db()
        self.assertFalse(self.link.is_verified)

    def test_stored_pre_final_snapshot_is_not_evidence(self):
        self.archived(minutes_after=35)
        self.assertEqual(verify_saved_bsd(apply=True).get("ready", 0), 0)
        self.link.refresh_from_db()
        self.assertFalse(self.link.is_verified)

    def test_name_reverse_and_kickoff_mismatch_blocked(self):
        self.archived()
        self.link.external_home_name = self.away.name
        self.link.external_away_name = self.home.name
        self.link.save(update_fields=["external_home_name", "external_away_name"])
        self.assertEqual(verify_saved_bsd(apply=True).get("verified_links", 0), 0)
        self.link.external_home_name = self.home.name
        self.link.external_away_name = self.away.name
        self.link.source_kickoff += timedelta(minutes=5)
        self.link.save(update_fields=[
            "external_home_name", "external_away_name", "source_kickoff"
        ])
        self.assertEqual(verify_saved_bsd(apply=True).get("verified_links", 0), 0)

    def test_duplicate_canonical_claim_and_score_conflict_blocked(self):
        self.archived()
        conflicting = ProviderMatchLink.objects.create(
            provider=self.provider, match=self.match,
            external_match_id="445567",
            is_safe=True, is_verified=False,
        )
        self.assertEqual(verify_saved_bsd(apply=True)["collision_blocked"], 1)
        conflicting.delete()
        self.link.source_home_score = 9
        self.link.save(update_fields=["source_home_score"])
        self.assertEqual(verify_saved_bsd(apply=True)["score_conflict_blocked"], 1)

    def test_cursor_and_invalid_bounds(self):
        self.archived()
        self.assertEqual(verify_saved_bsd(
            after_link_id=self.link.pk, now=self.now,
        ).get("scanned", 0), 0)
        for args in ({"limit": 0}, {"days": 0}, {"after_link_id": -1}):
            with self.assertRaises(ValueError):
                verify_saved_bsd(**args)
