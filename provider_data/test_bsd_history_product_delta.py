"""M1: 9-day-old verified saved BSD receipt -> public schema-5 Match Center."""
import gzip
import hashlib
import json
from datetime import timedelta
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from football.models import Match, RawMatchData, Season, Team, Tournament
from predictions.services.product_sync import (
    import_product_payload, read_product_payload,
)
from provider_data.archive_models import ProviderArchiveReceipt, ProviderArchiveTask
from provider_data.models import Provider, ProviderMatchLink
from provider_data.services.bsd_archive_recovery import recover_saved_bsd_match_details
from web.services.match_center import build_match_center


class BSDVerifiedHistoryProductTests(TestCase):
    def setUp(self):
        self.now = timezone.now().replace(microsecond=0)
        self.bsd = Provider.objects.create(
            slug="bsd_football", name="BSD", is_enabled=True,
        )
        t = Tournament.objects.create(name="Active Historical Product League")
        s = Season.objects.create(tournament=t, name="2026")
        h = Team.objects.create(name="Archived Home")
        a = Team.objects.create(name="Archived Away")
        self.match = Match.objects.create(
            tournament=t, season=s, home_team=h, away_team=a,
            start_timestamp=self.now - timedelta(days=9),
            status="finished", home_score=2, away_score=1,
        )
        self.link = ProviderMatchLink.objects.create(
            provider=self.bsd, match=self.match,
            external_match_id="96550",
            source_kickoff=self.match.start_timestamp,
            is_safe=True, is_verified=True,
        )

    def _save_receipt(self, suffix, payload):
        endpoint = f"/events/{self.link.external_match_id}/{suffix}/"
        raw = json.dumps(payload).encode()
        task = ProviderArchiveTask.objects.create(
            provider=self.bsd, endpoint=endpoint,
            request_hash=hashlib.sha256(endpoint.encode()).hexdigest(),
        )
        return ProviderArchiveReceipt.objects.create(
            provider=self.bsd, task=task,
            endpoint=endpoint, http_status=200, payload_json_valid=True,
            observed_at=self.match.start_timestamp + timedelta(hours=3),
            raw_body_gzip=gzip.compress(raw), raw_body_size=len(raw),
            raw_sha256=hashlib.sha256(raw).hexdigest(),
        )

    def _recover(self):
        self._save_receipt("stats", {
            "stats": {
                "home": {"total_shots": 7, "ball_possession": 64, "corner_kicks": 4},
                "away": {"total_shots": 3, "ball_possession": 36, "corner_kicks": 1},
            },
        })
        players = lambda side: [
            {"id": i + 100, "name": f"{side} player {i}", "number": i + 1}
            for i in range(8)
        ]
        self._save_receipt("lineups", {
            "lineup_status": "confirmed", "beta": False,
            "lineups": {
                "home": {"formation": "4-4-2", "players": players("Home")},
                "away": {"formation": "4-3-3", "players": players("Away")},
            },
        })
        result = recover_saved_bsd_match_details(apply=True, now=self.now)
        self.assertEqual(result["team_match_stats.saved"], 1)
        self.assertEqual(result["lineups.saved"], 1)

    def test_real_saved_receipts_reach_schema5_web_without_http(self):
        self._recover()
        with TemporaryDirectory() as folder:
            output = Path(folder) / "bsd-history.json.gz"
            preview_out = StringIO()
            call_command("export_verified_bsd_history", stdout=preview_out)
            self.assertIn('"selected_matches": 1', preview_out.getvalue())
            self.assertFalse(output.exists())
            self.assertFalse(RawMatchData.objects.exists())

            with patch("requests.sessions.Session.request",
                       side_effect=AssertionError("HTTP attempted")):
                applied = StringIO()
                call_command(
                    "export_verified_bsd_history",
                    "--apply", "--output", str(output),
                    "--limit", "10", stdout=applied,
                )
            self.assertIn('"exported_matches": 1', applied.getvalue())
            self.assertIn('"exported_raw": 2', applied.getvalue())
            self.assertTrue(output.exists())
            payload = read_product_payload(output)
            self.assertEqual(payload["schema_version"], 5)
            self.assertEqual(
                {row["id"] for row in payload["sections"]["football.Match"]["rows"]},
                {self.match.pk},
            )
            rows = payload["sections"]["football.RawMatchData"]["rows"]
            self.assertEqual(len(rows), 2)
            self.assertEqual({r["provider"] for r in rows}, {"bsd_football"})
            self.assertEqual({r["data_type"] for r in rows},
                             {"statistics", "lineups"})
            self.assertTrue(all(
                r["data"]["_source"]["normalizer"]
                == "verified_multisource_match_center_v1"
                for r in rows
            ))
            # Public importer accepts the exact schema and dependencies,
            # but the local collector test database is not altered.
            imported = import_product_payload(payload, dry_run=True)
            self.assertIn("football.RawMatchData", imported)
            center = build_match_center(self.match)
            shots = {s["key"]: s for s in center["statistics"]}["Total Shots"]
            self.assertEqual(shots["home"], 7)
            self.assertEqual(shots["away"], 3)
            self.assertEqual(center["statistics_field_sources"]["Total Shots"]["home"],
                             "bsd_football")
            self.assertEqual(center["lineup_source"], "bsd_football")

            again = StringIO()
            call_command(
                "export_verified_bsd_history",
                "--apply", "--output", str(output), stdout=again,
            )
            self.assertEqual(
                RawMatchData.objects.filter(match=self.match, provider="bsd_football").count(), 2,
            )

    def test_unverified_link_never_reaches_preview_or_payload(self):
        self._recover()
        self.link.is_verified = False
        self.link.save(update_fields=["is_verified"])
        output = StringIO()
        call_command("export_verified_bsd_history", stdout=output)
        self.assertIn('"selected_matches": 0', output.getvalue())
        self.assertFalse(RawMatchData.objects.exists())

    def test_live_fixture_excluded_and_explicit_target_bound_enforced(self):
        self._recover()
        self.match.status = "live"
        self.match.save(update_fields=["status"])
        output = StringIO()
        call_command("export_verified_bsd_history", stdout=output)
        self.assertIn('"selected_matches": 0', output.getvalue())
        self.assertFalse(RawMatchData.objects.exists())
        from provider_data.services.multisource_match_center import project_multisource_details
        with self.assertRaisesMessage(ValueError, "requires match_ids"):
            project_multisource_details(historical_days=365)

    def test_cursor_and_preview_do_not_write(self):
        self._recover()
        output = StringIO()
        call_command(
            "export_verified_bsd_history", "--after-match-id", str(self.match.pk),
            stdout=output,
        )
        self.assertIn('"selected_matches": 0', output.getvalue())
        self.assertFalse(RawMatchData.objects.exists())

    def test_canonical_statistics_are_not_overwritten(self):
        self._recover()
        RawMatchData.objects.create(
            match=self.match, provider="api_football", data_type="statistics",
            data={"response": [
                {"team": {"name": "Archived Home"},
                 "statistics": [{"type": "Total Shots", "value": 50}]},
                {"team": {"name": "Archived Away"},
                 "statistics": [{"type": "Total Shots", "value": 20}]},
            ]},
        )
        with TemporaryDirectory() as folder:
            output = Path(folder) / "history.gz"
            call_command(
                "export_verified_bsd_history", "--apply", "--output", str(output),
                stdout=StringIO(),
            )
            payload = read_product_payload(output)
            self.assertEqual(
                {row["provider"] for row in payload["sections"]["football.RawMatchData"]["rows"]},
                {"bsd_football"},
            )
            rows = {r["key"]: r for r in build_match_center(self.match)["statistics"]}
            self.assertEqual(rows["Total Shots"]["home"], 50)
