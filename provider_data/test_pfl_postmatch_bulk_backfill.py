"""One-shot PFL backfill: provider pacing and quota separation from timer."""
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import HTTPError

from django.contrib.contenttypes.models import ContentType
from django.test import TestCase
from django.utils import timezone

from football.models import Match, RawMatchData, Season, Team, Tournament
from predictions.services.product_sync import read_product_payload
from provider_data.management.commands.backfill_pfl_postmatch_protocols import backfill
from provider_data.management.commands.collect_pfl_postmatch_protocols import collect
from provider_data.models import (
    Provider, ProviderEntityLink, ProviderFetchRun, ProviderMatchLink,
    ProviderRawSnapshot,
)
from provider_data.test_pfl_postmatch_protocols import official_print
from provider_data.test_pfl_postmatch_events import card


class PFLManualBackfillTests(TestCase):
    def setUp(self):
        self.provider = Provider.objects.create(
            slug="pfl_official", name="PFL Official", is_enabled=False,
        )
        self.home = Team.objects.create(name="Нива")
        self.away = Team.objects.create(name="Чернігів")
        ct = ContentType.objects.get_for_model(Team)
        for native, team in (("1170", self.home), ("1532", self.away)):
            ProviderEntityLink.objects.create(
                provider=self.provider, entity_type="team",
                external_id=native, canonical_content_type=ct,
                canonical_object_id=team.pk, decision="accepted",
                confidence=1, evidence={"automated_audit": True},
            )
        now = timezone.now()
        for name, natives in (
            ("Persha Liga", ("18201", "18202")),
            ("Druha Liga", ("28201", "28202")),
        ):
            tournament = Tournament.objects.create(name=name, country_code="UA")
            season = Season.objects.create(tournament=tournament, name="2026/27")
            for i, native in enumerate(natives):
                match = Match.objects.create(
                    home_team=self.home, away_team=self.away,
                    tournament=tournament, season=season,
                    start_timestamp=now - timedelta(days=3, hours=i),
                    status="finished", home_score=0, away_score=0,
                )
                ProviderMatchLink.objects.create(
                    provider=self.provider, match=match,
                    external_match_id=native,
                    external_home_team_id="1170", external_away_team_id="1532",
                    source_kickoff=match.start_timestamp,
                    source_home_score=0, source_away_score=0,
                    is_safe=True, evidence={"automated_checks_passed": True},
                )

    @staticmethod
    def html_response(req, timeout):
        class Response:
            status = 200
            def __init__(self, html): self.html = html
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def read(self, maximum): return self.html.encode("utf8")
        if "/game/print/" in req.full_url:
            return Response(official_print(home_score=0, away_score=0))
        return Response("<html><body>" +
                        card("72", "icon-yellow", "Другий Богдан") +
                        "</body></html>")

    def test_one_shot_gets_past_16_http_but_timer_stays_capped(self):
        now = timezone.now()
        for i in range(17):
            ProviderFetchRun.objects.create(
                provider=self.provider,
                capability="events", scope_key=f"pfl:protocol:past{i}:index",
                started_at=now,
            )
        with patch(
            "provider_data.management.commands.collect_pfl_postmatch_protocols.urlopen",
            side_effect=AssertionError("Standard cap must block HTTP"),
        ):
            regular = collect(apply=True, max_matches=1)
        self.assertEqual(regular["http"], 0)

        with TemporaryDirectory() as tmp, patch(
            "provider_data.management.commands.collect_pfl_postmatch_protocols.urlopen",
            side_effect=self.html_response,
        ), patch(
            "provider_data.management.commands.collect_pfl_postmatch_protocols.time.sleep",
        ), patch(
            "provider_data.management.commands.backfill_pfl_postmatch_protocols.time.sleep",
        ):
            result = backfill(
                apply=True, output_dir=tmp, max_fixtures=4, max_http=8,
            )
            self.assertEqual(result["processed"], 4)
            self.assertEqual(result["http"], 8)
            self.assertEqual(result["delta_packages"], 2)
            self.assertEqual(result["typed_saved"], 8)
            self.assertEqual(result["stopped_reason"], "MAX_HTTP_THIS_RUN")
            queue = list(Path(tmp).glob("pfl-*.json.gz"))
            self.assertEqual(len(queue), 2)
            raw_count = 0
            for file in queue:
                payload = read_product_payload(file)
                raws = [
                    r for r in payload["sections"]["football.RawMatchData"]["rows"]
                    if r["provider"] == "pfl_official"
                    and r["data_type"] in ("lineups", "event")
                ]
                raw_count += len(raws)
            self.assertEqual(raw_count, 8)
            self.assertEqual(ProviderRawSnapshot.objects.count(), 8)
            self.assertEqual(RawMatchData.objects.count(), 8)
            # Same 4 source fixtures cannot be fetched a second time.
            self.assertEqual(collect(backfill=True)["eligible"], 0)

    def test_429_stops_entire_backfill_and_preserves_receipt(self):
        def refused(req, timeout):
            raise HTTPError(req.full_url, 429, "Too Many Requests", {}, None)
        with TemporaryDirectory() as tmp, patch(
            "provider_data.management.commands.collect_pfl_postmatch_protocols.urlopen",
            side_effect=refused,
        ), patch(
            "provider_data.management.commands.backfill_pfl_postmatch_protocols.time.sleep",
        ):
            result = backfill(apply=True, output_dir=tmp, max_fixtures=40)
        self.assertEqual(result["http"], 1)
        self.assertEqual(result["stopped_reason"], "PROVIDER_ERROR_OR_QUOTA")
        self.assertEqual(ProviderFetchRun.objects.count(), 1)
        self.assertEqual(ProviderRawSnapshot.objects.count(), 0)

    def test_bad_print_does_not_starve_other_verified_fixtures(self):
        first = {"failed": False}

        def mixed(req, timeout):
            if "/game/print/" in req.full_url and not first["failed"]:
                first["failed"] = True
                class Invalid:
                    status = 200
                    def __enter__(self): return self
                    def __exit__(self, *args): return False
                    def read(self, maximum):
                        return ("<html><body>" + "not a squad " * 35 +
                                "</body></html>").encode()
                return Invalid()
            return self.html_response(req, timeout)

        with TemporaryDirectory() as tmp, patch(
            "provider_data.management.commands.collect_pfl_postmatch_protocols.urlopen",
            side_effect=mixed,
        ), patch(
            "provider_data.management.commands.collect_pfl_postmatch_protocols.time.sleep",
        ), patch(
            "provider_data.management.commands.backfill_pfl_postmatch_protocols.time.sleep",
        ):
            summary = backfill(
                apply=True, output_dir=tmp, max_fixtures=4, max_http=8,
            )
        self.assertEqual(summary["http"], 8)
        self.assertEqual(summary["source_semantic_failures"], 1)
        self.assertEqual(summary["processed"], 3)
        self.assertEqual(len(summary["unresolved_native_ids"]), 1)

    def test_preview_and_reserve_do_not_touch_http_or_database(self):
        with patch(
            "provider_data.management.commands.collect_pfl_postmatch_protocols.urlopen",
            side_effect=AssertionError("Preview must be offline"),
        ):
            result = backfill()
        self.assertEqual(result["mode"], "PREVIEW")
        self.assertEqual(result["initial_first"], 2)
        self.assertEqual(result["initial_second"], 2)
        self.assertEqual(ProviderFetchRun.objects.count(), 0)
        with TemporaryDirectory() as tmp, patch(
            "provider_data.management.commands.collect_pfl_postmatch_protocols.urlopen",
            side_effect=AssertionError("Insufficient HTTP reserve"),
        ):
            res = backfill(apply=True, output_dir=tmp, max_http=2)
        self.assertEqual(res["stopped_reason"], "INSUFFICIENT_HTTP_RESERVE_FOR_BATCH")
        self.assertEqual(res["http"], 0)
