"""Regression: offline saved official PFL HTML must reproduce shipped Match Center."""
from datetime import timedelta
from tempfile import TemporaryDirectory
from pathlib import Path
from unittest.mock import patch

from django.contrib.contenttypes.models import ContentType
from django.test import TestCase
from django.utils import timezone

from football.models import Match, RawMatchData, Season, Team, Tournament
from predictions.services.product_sync import (
    read_product_payload, import_product_payload,
)
from provider_data.management.commands.project_pfl_postmatch_protocols import project
from provider_data.management.commands.export_pfl_verified_stored_protocols import (
    export_verified_protocols, select_verified_protocols,
)
from provider_data.models import Provider, ProviderEntityLink, ProviderMatchLink, ProviderRawSnapshot
from provider_data.services.pfl_postmatch_protocol import VERSION as PRINT_VERSION
from provider_data.test_pfl_postmatch_protocols import official_print
from provider_data.test_pfl_postmatch_events import official_index


class PFLStoredOfficialDeliveryTests(TestCase):
    def setUp(self):
        now = timezone.now().replace(microsecond=0)
        self.provider = Provider.objects.create(
            slug="pfl_official", name="PFL", is_enabled=False,
        )
        home, away = (Team.objects.create(name=name)
                      for name in ("Нива", "Чернігів"))
        league = Tournament.objects.create(
            name="Перша ліга", country_code="UA",
        )
        season = Season.objects.create(
            tournament=league, name="2026/27",
        )
        tct = ContentType.objects.get_for_model(Team)
        for native, canonical in (("1170", home), ("1532", away)):
            ProviderEntityLink.objects.create(
                provider=self.provider, entity_type="team",
                external_id=native, decision="accepted", confidence=1.0,
                canonical_content_type=tct,
                canonical_object_id=canonical.pk,
                evidence={"automated_audit": True},
            )
        self.match = Match.objects.create(
            home_team=home, away_team=away, tournament=league,
            season=season, start_timestamp=now - timedelta(days=2),
            status="finished", home_score=0, away_score=0,
        )
        second = Match.objects.create(
            home_team=home, away_team=away, tournament=league,
            season=season, start_timestamp=now - timedelta(days=3),
            status="finished", home_score=1, away_score=1,
        )
        for match, native, score in (
            (self.match, "16198", 0), (second, "16197", 1),
        ):
            ProviderMatchLink.objects.create(
                provider=self.provider, match=match,
                external_match_id=native,
                external_home_team_id="1170",
                external_away_team_id="1532",
                source_kickoff=match.start_timestamp,
                source_home_score=score, source_away_score=score,
                is_safe=True,
                evidence={"automated_checks_passed": True},
            )
        for part, html, kind in (
            ("print", official_print(home_score=0, away_score=0), "lineups"),
            ("index", official_index(), "events"),
        ):
            ProviderRawSnapshot.objects.create(
                provider=self.provider, capability=kind, phase="postmatch",
                endpoint="/game/" + part + "/16198",
                external_match_id="16198", semantic_status="success",
                http_status=200, fetched_at=now,
                collector_version=PRINT_VERSION, payload={"html": html},
            )
        result = project(apply=True, limit=2, native_match_ids=["16198"])
        self.assertEqual(result["saved"], 1)
        self.assertEqual(result["events"]["saved"], 1)

    def test_verified_lineup_and_events_export_without_any_http(self):
        before = list(RawMatchData.objects.order_by("pk").values_list(
            "pk", "data",
        ))
        with patch("requests.sessions.Session.request",
                   side_effect=AssertionError("Provider HTTP forbidden")):
            selected, report = select_verified_protocols(limit=20)
            self.assertEqual(report["scanned"], 1)  # other PFL link has no typed RAW
            self.assertEqual(report["matches_ready"], 1)
            self.assertEqual(report["lineups_ready"], 1)
            self.assertEqual(report["events_ready"], 1)
            self.assertNotIn("event_ready", report)
            self.assertEqual(len(selected[self.match.pk]), 2)
            preview = export_verified_protocols(limit=20)
            self.assertEqual(preview["exported_matches"], 0)
            with TemporaryDirectory() as root:
                path = Path(root) / "pfl-verified.json.gz"
                result = export_verified_protocols(
                    apply=True, output=str(path), limit=20,
                )
                self.assertEqual(result["exported_matches"], 1)
                self.assertEqual(result["exported_raw"], 2)
                payload = read_product_payload(path)
                self.assertEqual(payload["schema_version"], 5)
                self.assertEqual(
                    {r["id"] for r in payload["sections"]["football.Match"]["rows"]},
                    {self.match.pk},
                )
                rows = payload["sections"]["football.RawMatchData"]["rows"]
                self.assertEqual(len(rows), 2)
                self.assertEqual({r["data_type"] for r in rows},
                                 {"lineups", "event"})
                self.assertEqual({r["provider"] for r in rows},
                                 {"pfl_official"})
                stats = import_product_payload(payload, dry_run=True)
                self.assertEqual(stats["football.RawMatchData"]["updated"], 0)
                self.assertEqual(stats["football.RawMatchData"]["unchanged"], 2)
        self.assertEqual(list(RawMatchData.objects.order_by("pk").values_list(
            "pk", "data",
        )), before)

    def test_tampered_typed_event_is_excluded_but_lineup_survives(self):
        row = RawMatchData.objects.get(match=self.match, data_type="event")
        altered = dict(row.data)
        altered["response"] = []
        row.data = altered
        row.save(update_fields=["data"])
        chosen, report = select_verified_protocols()
        self.assertEqual(report["matches_ready"], 1)
        self.assertEqual(report["lineups_ready"], 1)
        self.assertEqual(report["events_ready"], 0)
        self.assertEqual(report["invalid_typed_source"], 1)
        self.assertEqual(len(chosen[self.match.pk]), 1)

    def test_missing_official_source_blocks_delivery(self):
        ProviderRawSnapshot.objects.filter(endpoint="/game/print/16198").update(
            semantic_status="error",
        )
        chosen, report = select_verified_protocols()
        self.assertEqual(report["matches_ready"], 0)
        self.assertFalse(chosen)

    def test_identity_or_league_conflict_blocks_delivery(self):
        link = ProviderMatchLink.objects.get(external_match_id="16198")
        link.evidence = {}
        link.save(update_fields=["evidence"])
        chosen, report = select_verified_protocols()
        self.assertFalse(chosen)
        self.assertEqual(report["blocked"], 1)

    def test_only_ukrainian_first_second_league(self):
        self.match.tournament.country_code = "GB"
        self.match.tournament.save(update_fields=["country_code"])
        chosen, report = select_verified_protocols()
        self.assertFalse(chosen)
        self.assertEqual(report["other_league"], 1)

    def test_cursor_and_output_guards(self):
        chosen, report = select_verified_protocols(
            after_match_id=self.match.pk, limit=20,
        )
        self.assertNotIn(self.match.pk, chosen)
        self.assertGreaterEqual(report["next_after_match_id"], self.match.pk)
        for arguments in (
            {"limit": 0}, {"limit": 101}, {"after_match_id": -1},
        ):
            with self.assertRaises(ValueError):
                select_verified_protocols(**arguments)
        with self.assertRaises(ValueError):
            export_verified_protocols(apply=True)
        with self.assertRaises(ValueError):
            export_verified_protocols(output="/tmp/not-allowed.json.gz")
        with self.assertRaises(ValueError):
            export_verified_protocols(
                apply=True, output="relative.json.gz",
            )
