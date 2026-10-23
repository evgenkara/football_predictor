"""M1 real-archive format regression: BSD saved bytes -> typed facts, HTTP=0."""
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
from provider_data.models import (
    Provider, ProviderMatchLink, ProviderRawSnapshot,
    ProviderMatchStatisticsObservation, ProviderMatchLineupObservation,
)
from provider_data.services.bsd_archive_recovery import recover_saved_bsd_match_details


class SavedBSDArchiveRecoveryTests(TestCase):
    def setUp(self):
        self.now = timezone.now().replace(microsecond=0)
        self.bsd = Provider.objects.create(
            slug="bsd_football", name="BSD", is_enabled=True,
        )
        league = Tournament.objects.create(name="Archived Fixtures")
        season = Season.objects.create(tournament=league, name="2026")
        home = Team.objects.create(name="Archive Home")
        away = Team.objects.create(name="Archive Away")
        self.match = Match.objects.create(
            tournament=league, season=season,
            home_team=home, away_team=away,
            start_timestamp=self.now - timedelta(days=9),
            status="finished", home_score=2, away_score=1,
        )
        self.link = ProviderMatchLink.objects.create(
            provider=self.bsd, match=self.match,
            external_match_id="886611", source_kickoff=self.match.start_timestamp,
            is_safe=True, is_verified=True,
        )
        self.saved = []

    def add_receipt(self, suffix, data, *, observed_at=None, tamper=False):
        endpoint = f"/events/886611/{suffix}/"
        raw = json.dumps(data, sort_keys=True).encode("utf-8")
        digest = hashlib.sha256(raw).hexdigest()
        task = ProviderArchiveTask.objects.create(
            provider=self.bsd, endpoint=endpoint, params={},
            request_hash=hashlib.sha256(endpoint.encode()).hexdigest(),
        )
        receipt = ProviderArchiveReceipt.objects.create(
            task=task, provider=self.bsd, endpoint=endpoint,
            params={}, http_status=200, payload_json_valid=True,
            observed_at=observed_at or self.match.start_timestamp + timedelta(hours=3),
            raw_body_gzip=gzip.compress(raw), raw_body_size=len(raw),
            raw_sha256="x" * 64 if tamper else digest,
        )
        self.saved.append(receipt)
        return receipt

    def stats(self):
        return {"stats": {
            "home": {"total_shots": 14, "ball_possession": 55,
                     "corner_kicks": 4},
            "away": {"total_shots": 8, "ball_possession": 45,
                     "corner_kicks": 3},
        }, "unmapped_source_field": {"preserve": True}}

    def lineups(self):
        def players(prefix):
            return [{"id": 2000 + i, "name": f"{prefix} {i}",
                     "number": i + 1, "position": "M"}
                    for i in range(8)]
        return {
            "lineup_status": "confirmed", "beta": False,
            "lineups": {
                "home": {"formation": "4-4-2", "players": players("Home"),
                         "substitutes": []},
                "away": {"formation": "4-3-3", "players": players("Away"),
                         "substitutes": []},
            },
        }

    def test_saved_archive_replay_recovers_finished_match_far_beyond_three_days(self):
        saved_stats = self.add_receipt("stats", self.stats())
        self.add_receipt("lineups", self.lineups())
        preview = recover_saved_bsd_match_details(now=self.now)
        self.assertEqual(preview["team_match_stats.ready"], 1)
        self.assertEqual(preview["lineups.ready"], 1)
        self.assertEqual(ProviderRawSnapshot.objects.count(), 0)
        self.assertEqual(ProviderMatchStatisticsObservation.objects.count(), 0)

        with patch("requests.sessions.Session.request",
                   side_effect=AssertionError("Provider HTTP attempted")):
            out = StringIO()
            call_command(
                "normalize_bsd_football_details",
                "--from-archive", "--apply", "--limit", "10",
                stdout=out,
            )
        self.assertIn("HTTP=0", out.getvalue())
        self.assertEqual(ProviderMatchStatisticsObservation.objects.count(), 1)
        self.assertEqual(ProviderMatchLineupObservation.objects.count(), 1)
        typed = ProviderMatchStatisticsObservation.objects.get()
        self.assertEqual(typed.stats["home_shots"], 14)
        self.assertEqual(typed.stats["away_corners"], 3)
        self.assertEqual(typed.snapshot.fetched_at, saved_stats.observed_at)
        self.assertEqual(
            typed.snapshot.metadata["source_archive_receipt_id"], saved_stats.pk,
        )
        self.assertEqual(
            typed.snapshot.payload["unmapped_source_field"], {"preserve": True},
        )
        self.assertEqual(ProviderRawSnapshot.objects.count(), 2)
        self.assertEqual(ProviderArchiveReceipt.objects.count(), 2)
        # History is no longer lost, and the next execution is idempotent.
        again = recover_saved_bsd_match_details(apply=True, now=self.now)
        self.assertEqual(again["already_recovered"], 2)
        self.assertEqual(ProviderRawSnapshot.objects.count(), 2)
        self.assertEqual(ProviderMatchStatisticsObservation.objects.count(), 1)

    def test_unverified_identity_never_reads_or_promotes_archived_details(self):
        self.add_receipt("stats", self.stats())
        self.link.is_verified = False
        self.link.save(update_fields=["is_verified"])
        result = recover_saved_bsd_match_details(apply=True, now=self.now)
        self.assertEqual(result["http"], 0)
        self.assertEqual(result.get("verified_links_scanned", 0), 0)
        self.assertFalse(ProviderRawSnapshot.objects.exists())
        self.assertFalse(ProviderMatchStatisticsObservation.objects.exists())

    def test_saved_bytes_wrong_hash_never_materialize(self):
        self.add_receipt("stats", self.stats(), tamper=True)
        result = recover_saved_bsd_match_details(apply=True, now=self.now)
        self.assertEqual(result["invalid_saved_bytes"], 1)
        self.assertFalse(ProviderRawSnapshot.objects.exists())

    def test_pre_final_snapshots_and_unconfirmed_xi_are_rejected(self):
        self.add_receipt(
            "stats", self.stats(),
            observed_at=self.match.start_timestamp + timedelta(minutes=35),
        )
        xi = self.lineups()
        xi["lineup_status"] = "predicted"
        self.add_receipt("lineups", xi)
        result = recover_saved_bsd_match_details(apply=True, now=self.now)
        self.assertEqual(result["unsupported_or_empty"], 1)
        self.assertFalse(ProviderRawSnapshot.objects.exists())

    def test_resume_cursor_does_not_reprocess_prior_link(self):
        self.add_receipt("stats", self.stats())
        result = recover_saved_bsd_match_details(
            now=self.now, after_link_id=self.link.pk,
        )
        self.assertEqual(result.get("verified_links_scanned", 0), 0)
        with self.assertRaisesRegex(ValueError, "after_link_id"):
            recover_saved_bsd_match_details(after_link_id=-1)
