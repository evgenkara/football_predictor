"""One real pipeline integration acceptance: fair PFL 1st/2nd division coverage."""
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.contenttypes.models import ContentType
from django.test import TestCase
from django.utils import timezone

from football.models import Match, RawMatchData, Season, Team, Tournament
from provider_data.models import (
    Provider, ProviderEntityLink, ProviderFetchRun,
    ProviderMatchLink, ProviderRawSnapshot,
)
from provider_data.management.commands.run_pfl_postmatch_coverage import (
    league_kind, run, select_backlog,
)
from provider_data.test_pfl_postmatch_protocols import official_print
from provider_data.test_pfl_postmatch_events import card
from predictions.services.product_sync import read_product_payload


class OfficialPFLPostmatchCoverageTests(TestCase):
    def setUp(self):
        now = timezone.now()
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
        self.links = []
        for title, country, ids in (
            ("Ukraine First League", "UA", ("18001", "18002")),
            ("Друга ліга", "UA", ("28001", "28002")),
        ):
            league = Tournament.objects.create(name=title, country_code=country)
            season = Season.objects.create(tournament=league, name="2026/27")
            for i, native in enumerate(ids):
                match = Match.objects.create(
                    home_team=self.home, away_team=self.away,
                    tournament=league, season=season,
                    start_timestamp=now - timedelta(days=3, hours=i),
                    status="finished", home_score=0, away_score=0,
                )
                self.links.append(ProviderMatchLink.objects.create(
                    provider=self.provider, match=match,
                    external_match_id=native,
                    external_home_team_id="1170",
                    external_away_team_id="1532",
                    source_kickoff=match.start_timestamp,
                    source_home_score=0, source_away_score=0,
                    is_safe=True, evidence={"automated_checks_passed": True},
                ))

    def test_scoped_first_second_only_and_fair_selection(self):
        chosen, info = select_backlog()
        self.assertEqual(info["verified"], 4)
        self.assertEqual(info["unknown_league"], 0)
        self.assertEqual({league_kind(l.match.tournament) for l in chosen},
                         {"first", "second"})
        self.assertEqual(len(chosen), 2)
        only_first, _ = select_backlog(league="first")
        self.assertEqual(len(only_first), 2)
        self.assertTrue(all(league_kind(l.match.tournament) == "first"
                            for l in only_first))
        self.assertIsNone(league_kind(Tournament(
            name="Premier League", country_code="UA"
        )))
        self.assertIsNone(league_kind(Tournament(
            name="First League", country_code="GB"
        )))
        self.assertEqual(league_kind(Tournament(
            name="Вторая лига", country_code=""
        )), "second")

    def test_no_http_preview_and_refuse_staging_enable(self):
        with patch(
            "provider_data.management.commands.collect_pfl_postmatch_protocols.urlopen",
            side_effect=AssertionError("Preview called provider"),
        ):
            preview = run()
        self.assertEqual(preview["http"], 0)
        self.assertEqual(len(preview["selected"]), 2)
        self.assertEqual(RawMatchData.objects.count(), 0)
        self.assertEqual(ProviderFetchRun.objects.count(), 0)
        self.provider.is_enabled = True
        self.provider.save(update_fields=["is_enabled"])
        self.assertEqual(select_backlog()[0], [])

    def test_end_to_end_two_leagues_http4_typed4_exact_delta(self):
        class Response:
            status = 200

            def __init__(self, html):
                self.html = html

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, maximum):
                return self.html.encode("utf-8")

        def reply(req, timeout):
            self.assertIn("pfl.ua/game/", req.full_url)
            if "/game/print/" in req.full_url:
                return Response(official_print(home_score=0, away_score=0))
            return Response(
                "<html><body>" +
                card("72", "icon-yellow", "Другий Богдан") +
                "</body></html>"
            )

        with TemporaryDirectory() as tmp, patch(
            "provider_data.management.commands.collect_pfl_postmatch_protocols.urlopen",
            side_effect=reply,
        ), patch(
            "provider_data.management.commands.collect_pfl_postmatch_protocols.time.sleep",
        ):
            first = run(apply=True, output_dir=tmp)
            self.assertEqual(first["http"], 4)
            self.assertEqual(first["saved"], 4)
            self.assertEqual(first["blocked"], 0)
            self.assertTrue(first["delta_file"])
            payload = read_product_payload(first["delta_file"])
            match_ids = set(first["canonical_ids"])
            self.assertEqual(
                {r["id"] for r in payload["sections"]["football.Match"]["rows"]},
                match_ids,
            )
            raw = [
                r for r in payload["sections"]["football.RawMatchData"]["rows"]
                if r["provider"] == "pfl_official"
                and r["data_type"] in ("lineups", "event")
            ]
            self.assertEqual(len(raw), 4)
            self.assertEqual({r["match_id"] for r in raw}, match_ids)
            self.assertEqual(
                RawMatchData.objects.filter(provider="pfl_official").count(), 4
            )
            self.assertEqual(ProviderRawSnapshot.objects.count(), 4)
            self.assertEqual(ProviderFetchRun.objects.count(), 4)

            # Completed fixtures are not downloaded again; the next cycle
            # moves to the remaining two validated league fixtures.
            chosen, _ = select_backlog()
            self.assertEqual(len(chosen), 2)
            self.assertTrue(set(l.external_match_id for l in chosen).isdisjoint(
                first["selected"]
            ))
            self.assertEqual(len(list(Path(tmp).glob("pfl-*.json.gz"))), 1)

    def test_hard_daily_budget_and_failed_cooldown_never_bypass(self):
        for idx in range(16):
            ProviderFetchRun.objects.create(
                provider=self.provider, capability="events",
                scope_key=f"pfl:protocol:old{idx}:index",
                started_at=timezone.now(), request_count=1,
            )
        with TemporaryDirectory() as tmp, patch(
            "provider_data.management.commands.collect_pfl_postmatch_protocols.urlopen",
            side_effect=AssertionError("Quota must protect HTTP"),
        ):
            summary = run(apply=True, output_dir=tmp)
        self.assertEqual(summary["http"], 0)
        self.assertEqual(summary["saved"], 0)
        self.assertEqual(ProviderRawSnapshot.objects.count(), 0)

    def test_cooldown_and_backpressure_no_extra_http(self):
        ProviderFetchRun.objects.create(
            provider=self.provider, capability="events",
            scope_key="pfl:protocol:18002:print",
            started_at=timezone.now(), request_count=1,
        )
        chosen, info = select_backlog(league="first")
        self.assertIn("18002", [l.external_match_id for l in chosen])
        # The source collector still decides whether index is due.
        self.assertEqual(info["verified"], 4)
        with TemporaryDirectory() as tmp:
            for i in range(100):
                (Path(tmp) / f"pfl-{i}.json.gz").touch()
            with patch(
                "provider_data.management.commands.collect_pfl_postmatch_protocols.urlopen",
                side_effect=AssertionError("No HTTP under backpressure"),
            ):
                with self.assertRaisesRegex(RuntimeError, "backpressure"):
                    run(apply=True, output_dir=tmp)

    def test_empty_backlog_has_complete_report_without_http(self):
        ProviderMatchLink.objects.filter(provider=self.provider).delete()
        selected, report = select_backlog()
        self.assertEqual(selected, [])
        self.assertEqual(report["links_scanned"], 0)
        self.assertEqual(report["unmapped_competitions"], {})
        with patch(
            "provider_data.management.commands.collect_pfl_postmatch_protocols.urlopen",
            side_effect=AssertionError("No verified PFL fixture: no HTTP"),
        ):
            self.assertEqual(run(apply=False)["selected"], [])

    def test_no_wrong_league_when_tournament_title_unknown(self):
        for link in self.links:
            link.match.tournament.name = "Regional U19 League"
            link.match.tournament.save(update_fields=["name"])
        selected, report = select_backlog()
        self.assertEqual(selected, [])
        self.assertEqual(report["unknown_league"], 4)
