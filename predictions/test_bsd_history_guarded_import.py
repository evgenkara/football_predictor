"""M1 VPS safe import: schema-v5 product dependencies, create-only BSD facts."""
from copy import deepcopy
from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone

from football.models import Match, RawMatchData, Season, Team, Tournament
from predictions.management.commands.import_verified_bsd_history import (
    import_verified_bsd,
)
from predictions.services.product_sync import build_live_delta_payload


class StrictBSDHistoricalImportTests(TestCase):
    def setUp(self):
        now = timezone.now()
        league = Tournament.objects.create(name="BSD safe import league")
        season = Season.objects.create(tournament=league, name="2026")
        home = Team.objects.create(name="BSD Home")
        away = Team.objects.create(name="BSD Away")
        self.match = Match.objects.create(
            tournament=league, season=season,
            home_team=home, away_team=away,
            start_timestamp=now - timedelta(days=8),
            status="finished", home_score=2, away_score=1,
        )
        self.original = RawMatchData.objects.create(
            match=self.match, provider="bsd_football", data_type="statistics",
            data={
                "response": [
                    {"team": {"name": home.name}, "statistics": [
                        {"type": "Total Shots", "value": 8},
                        {"type": "Corner Kicks", "value": 3},
                    ]},
                    {"team": {"name": away.name}, "statistics": [
                        {"type": "Total Shots", "value": 4},
                        {"type": "Corner Kicks", "value": 2},
                    ]},
                ],
                "_source": {
                    "normalizer": "verified_multisource_match_center_v1",
                    "provider": "bsd_football", "external_match_id": "12345",
                    "snapshot_id": 123,
                    "snapshot_fetched_at":
                        (self.match.start_timestamp + timedelta(hours=3)).isoformat(),
                },
            },
        )
        self.payload = build_live_delta_payload(
            now=now, since=now - timedelta(minutes=1),
            explicit_match_ids=[self.match.pk], max_matches=100,
        )
        self.assertEqual(
            len(self.payload["sections"]["football.RawMatchData"]["rows"]), 1
        )

    def test_create_only_then_idempotent_again_no_http(self):
        self.original.delete()
        with patch("requests.sessions.Session.request",
                   side_effect=AssertionError("provider network")):
            preview = import_verified_bsd(self.payload, dry_run=True)
            self.assertEqual(preview["created"], 1)
            self.assertFalse(RawMatchData.objects.exists())
            out = import_verified_bsd(self.payload)
            self.assertEqual(out["created"], 1)
            self.assertEqual(out["http"], 0)
            again = import_verified_bsd(self.payload)
            self.assertEqual(again["created"], 0)
            self.assertEqual(again["unchanged"], 1)
        self.match.refresh_from_db()
        self.assertEqual(self.match.home_score, 2)

    def test_conflicting_old_bsd_fact_blocks_without_mutation(self):
        row = RawMatchData.objects.get(pk=self.original.pk)
        source = self.payload["sections"]["football.RawMatchData"]["rows"][0]
        source["data"]["response"][0]["statistics"][0]["value"] = 90
        with self.assertRaisesRegex(ValueError, "would be overwritten"):
            import_verified_bsd(self.payload)
        row.refresh_from_db()
        self.assertEqual(row.data["response"][0]["statistics"][0]["value"], 8)

    def test_match_update_cannot_commit_with_new_raw(self):
        self.original.delete()
        self.payload["sections"]["football.Match"]["rows"][0]["home_score"] = 9
        with self.assertRaisesRegex(ValueError, "attempted an update"):
            import_verified_bsd(self.payload)
        self.match.refresh_from_db()
        self.assertEqual(self.match.home_score, 2)
        self.assertFalse(RawMatchData.objects.exists())

    def test_absent_canonical_match_rejected(self):
        self.payload["sections"]["football.Match"]["rows"][0]["id"] += 10000
        self.payload["sections"]["football.RawMatchData"]["rows"][0]["match_id"] += 10000
        with self.assertRaisesRegex(ValueError, "missing on VPS"):
            import_verified_bsd(self.payload)

    def test_provider_schema_and_time_provenance_fail_closed(self):
        cases = [
            lambda p: p.update(schema_version=6),
            lambda p: p["sections"]["football.RawMatchData"]["rows"][0].update(
                provider="api_football"),
            lambda p: p["sections"]["football.RawMatchData"]["rows"][0]["data"]["_source"].update(
                snapshot_fetched_at=(self.match.start_timestamp - timedelta(days=1)).isoformat()
            ),
            lambda p: p["sections"]["football.RawMatchData"]["rows"][0]["data"]["_source"].update(
                normalizer="untrusted"),
        ]
        for edit in cases:
            payload = deepcopy(self.payload)
            edit(payload)
            with self.assertRaises(ValueError):
                import_verified_bsd(payload, dry_run=True)

    def test_duplicate_fact_and_forbidden_section_rejected(self):
        bad = deepcopy(self.payload)
        raw = bad["sections"]["football.RawMatchData"]["rows"]
        raw.append(deepcopy(raw[0]))
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            import_verified_bsd(bad)
        bad = deepcopy(self.payload)
        bad["sections"]["predictions.OfficialPick"]["rows"].append({"id": 999})
        with self.assertRaisesRegex(ValueError, "Forbidden non-BSD"):
            import_verified_bsd(bad)

    def test_response_wrong_team_order_is_rejected(self):
        bad = deepcopy(self.payload)
        row = bad["sections"]["football.RawMatchData"]["rows"][0]
        row["data"]["response"].reverse()
        with self.assertRaisesRegex(ValueError, "team identity mismatch"):
            import_verified_bsd(bad)
        self.assertEqual(RawMatchData.objects.get(pk=self.original.pk).data,
                         self.original.data)
