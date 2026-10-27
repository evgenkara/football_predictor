"""PFL create-only web import gates: no overwrites, no canonical writes, no HTTP."""
from datetime import timedelta
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from django.utils import timezone

from football.models import Match, RawMatchData, Season, Team, Tournament
from predictions.management.commands.import_verified_pfl_protocols import (
    KIND, import_verified_pfl,
)
from predictions.services.product_sync import (
    build_live_delta_payload, write_product_payload,
)


class VerifiedPFLOfficialImportTests(TestCase):
    def setUp(self):
        self.now = timezone.now().replace(microsecond=0)
        home = Team.objects.create(name="Нива")
        away = Team.objects.create(name="Чернігів")
        league = Tournament.objects.create(
            name="Перша ліга", country_code="UA",
        )
        season = Season.objects.create(
            tournament=league, name="2026/27",
        )
        self.match = Match.objects.create(
            tournament=league, season=season,
            home_team=home, away_team=away,
            start_timestamp=self.now - timedelta(days=2),
            status="finished", home_score=0, away_score=0,
        )
        lineups = []
        for team, prefix in ((home, "Перший"), (away, "Другий")):
            lineups.append({
                "team": {"name": team.name},
                "formation": "", "coach": {"name": ""},
                "startXI": [{"player": {
                    "id": None, "name": f"{prefix} Игрок{i}",
                    "number": i, "pos": "", "grid": "",
                }} for i in range(1, 12)],
                "substitutes": [{"player": {
                    "id": None, "name": f"{prefix} Резерв",
                    "number": 12, "pos": "", "grid": "",
                }}],
            })
        events = [{
            "time": {"elapsed": 72, "extra": None},
            "team": {"id": None, "name": away.name},
            "player": {"id": None, "name": "Другий Игрок2"},
            "assist": {"id": None, "name": None},
            "type": "Card", "detail": "Yellow Card", "comments": "",
        }]
        stamp = (self.match.start_timestamp + timedelta(hours=3)).isoformat()
        self.facts = [
            RawMatchData.objects.create(
                match=self.match, provider="pfl_official", data_type=kind,
                data={"response":response, "_source":{
                    "provider":"pfl_official", "external_match_id":"16198",
                    "normalizer":"verified_multisource_match_center_v1",
                    "snapshot_id":i + 500,
                    "snapshot_fetched_at":stamp,
                    "source_normalizer":(
                        "pfl_postmatch_print_v1" if kind=="lineups"
                        else "pfl_postmatch_timeline_v7"
                    ),
                    "proof": (
                        "two_corrob_teams_exact_match_print_score"
                        if kind=="lineups" else
                        "verified_fixture_print_xi_timeline_glyphs_team_rosters_and_full_time_score"
                    ),
                    **({"print_snapshot_id":500} if kind=="event" else {}),
                }},
            )
            for i,(kind,response) in enumerate((
                ("lineups",lineups),("event",events),
            ))
        ]
        self.payload = build_live_delta_payload(
            now=self.now, since=self.now-timedelta(seconds=1),
            explicit_match_ids=[self.match.pk], max_matches=100,
        )
        self.payload["kind"] = KIND
        self.payload["sections"]["football.TournamentStandings"]["rows"] = []

    def test_existing_facts_are_idempotent(self):
        result = import_verified_pfl(self.payload)
        self.assertEqual(result["matches"], 1)
        self.assertEqual(result["created"], 0)
        self.assertEqual(result["unchanged"], 2)

    def test_missing_facts_dry_run_rolls_back_then_atomic_apply(self):
        ids = [obj.pk for obj in self.facts]
        RawMatchData.objects.all().delete()
        with patch("requests.sessions.Session.request",
                   side_effect=AssertionError("HTTP forbidden")):
            preview = import_verified_pfl(self.payload, dry_run=True)
            self.assertEqual(preview["created"], 2)
            self.assertFalse(RawMatchData.objects.exists())
            applied = import_verified_pfl(self.payload)
            self.assertEqual(applied["created"], 2)
            self.assertEqual(applied["unchanged"], 0)
            self.assertEqual(import_verified_pfl(self.payload)["unchanged"], 2)
        self.assertEqual(
            set(RawMatchData.objects.values_list("pk", flat=True)),
            set(ids),
        )

    def test_production_canonical_score_or_team_drift_fails_closed(self):
        self.payload["sections"]["football.Match"]["rows"][0]["home_score"] = 4
        with self.assertRaisesRegex(ValueError, "identity or result"):
            import_verified_pfl(self.payload)
        self.assertEqual(RawMatchData.objects.count(), 2)

    def test_existing_fact_conflict_never_replaced(self):
        old = self.facts[1]
        changed = dict(old.data)
        changed["response"] = []
        old.data = changed
        old.save(update_fields=["data"])
        with self.assertRaisesRegex(ValueError, "would be overwritten"):
            import_verified_pfl(self.payload)
        old.refresh_from_db()
        self.assertEqual(old.data["response"], [])

    def test_mixed_provider_or_unexpected_timeline_rejected(self):
        row = self.payload["sections"]["football.RawMatchData"]["rows"][1]
        row["data"]["_source"]["source_normalizer"] = "unknown_v8"
        with self.assertRaisesRegex(ValueError, "unverified PFL event"):
            import_verified_pfl(self.payload)
        row["data"]["_source"]["source_normalizer"] = "pfl_postmatch_timeline_v7"
        row["provider"] = "api_football"
        with self.assertRaisesRegex(ValueError, "invalid PFL fact"):
            import_verified_pfl(self.payload)

    def test_historical_v1_proof_is_version_bound(self):
        # Real PFL v1 archived events carry this earlier provenance label.
        # The exporting collector re-parses them with the CURRENT score
        # gate before including them in a verified protocol packet.
        event = next(
            row for row in self.payload["sections"]["football.RawMatchData"]["rows"]
            if row["data_type"] == "event"
        )
        source = event["data"]["_source"]
        source["source_normalizer"] = "pfl_postmatch_timeline_v1"
        source["proof"] = "verified_fixture_print_xi_timeline_glyphs_and_team_rosters"
        original = RawMatchData.objects.get(pk=event["id"])
        original.data = event["data"]
        original.save(update_fields=["data"])
        result = import_verified_pfl(self.payload, dry_run=True)
        self.assertEqual(result["events"], 1)
        self.assertTrue(result["dry_run"])

        # The same old proof must NOT bypass v2+ score-verifying contract.
        source["source_normalizer"] = "pfl_postmatch_timeline_v2"
        with self.assertRaisesRegex(ValueError, "unverified PFL event"):
            import_verified_pfl(self.payload, dry_run=True)
        source["source_normalizer"] = "pfl_postmatch_timeline_v1"
        source["proof"] = "invented"
        with self.assertRaisesRegex(ValueError, "unverified PFL event"):
            import_verified_pfl(self.payload, dry_run=True)

    def test_unrelated_schema_sections_not_allowed(self):
        self.payload["sections"]["football.TournamentStandings"]["rows"] = [{
            "id": 1,
        }]
        with self.assertRaisesRegex(ValueError, "Unrelated product"):
            import_verified_pfl(self.payload)

    def test_existing_canonical_dependency_drift_rolls_back(self):
        self.payload["sections"]["football.Team"]["rows"][0]["name"] = "Tampered"
        with self.assertRaisesRegex(ValueError, "canonical creation|attempted update"):
            import_verified_pfl(self.payload)
        self.assertFalse(Team.objects.filter(name="Tampered").exists())

    def test_management_command_accepts_exact_archive_dry_run(self):
        with TemporaryDirectory() as root:
            path = Path(root) / "pfl-verified.json.gz"
            write_product_payload(self.payload, path)
            out = StringIO()
            call_command("import_verified_pfl_protocols",
                         "--input", str(path), "--dry-run", stdout=out)
            self.assertIn("dry_run=True", out.getvalue())
            self.assertIn("created=0", out.getvalue())
            invalid = Path(root) / "unsupported.json.gz"
            write_product_payload({**self.payload, "kind": "unsupported"}, invalid)
            with self.assertRaises(CommandError):
                call_command("import_verified_pfl_protocols",
                             "--input", str(invalid),
                             "--dry-run", stdout=StringIO())
