"""Official PFL registered-roster end-to-end regression; zero external HTTP."""
from datetime import timedelta
from pathlib import Path
from urllib.error import HTTPError
from unittest.mock import patch

from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.test import TestCase
from django.utils import timezone
from django.utils.translation import override

from football.models import Match, Season, Team, Tournament
from provider_data.models import (Provider, ProviderEntityLink, ProviderMatchLink,
                                  ProviderRawSnapshot)
from provider_data.management.commands.collect_pfl_team_rosters import (
    MAX_PER_CYCLE, MAX_DAILY_HTTP, collect, corroborated_team,
    parse_official_roster,
)
from predictions.services.product_sync import (
    _import_public_rosters, _public_roster_rows,
)
from web.services.team_center import (_pfl_localized_position,
    _pfl_registered_squad, _build_team_squad)


def fake_pfl_html(count=12):
    players = []
    for i in range(count):
        players.append(
            f'<div>Номер:{i+1}</div>'
            f'<div>Футболіст: <a href="/player/view/{50000+i}">'
            f'Гравець Тестовий {i+1}</a></div>'
            '<div>Дата народження: 10.02.02</div>'
            '<div>Амплуа:Півзахисник</div>'
        )
    return ("<html><body><h3>Нива (Тернопіль)</h3>"
            "<h4>Склад команди</h4>"
            + "".join(players) + "<h4>Картки футболіста</h4></body></html>")


def actual_pfl_html(count=15):
    """PFL layout: surname text before an anchor holding name/patronymic."""
    chunks = []
    for i in range(count):
        surname = "Борячук" if i == 0 else f"Прізвище{i}"
        chunks.append(
            f'<div>Номер:{i + 1}</div>'
            f'<div>Футболіст: {surname} '
            f'<a href="/player/view/{67000+i}">'
            f'Андрій Васильович</a></div>'
            '<div>Дата народження:23.04.96</div>'
            '<div>Амплуа:Нападник</div>'
        )
    return "<h3>Склад команди</h3>" + "".join(chunks) + \
           "<h4>Картки футболіста</h4>"


class PflRegisteredRosterTest(TestCase):
    def setUp(self):
        self.now = timezone.now()
        self.provider = Provider.objects.create(
            slug="pfl_official", name="PFL", is_enabled=False,
        )
        self.team = Team.objects.create(name="Нива Тернопіль")
        self.other = Team.objects.create(name="Чернігів")
        tournament = Tournament.objects.create(name="Ukraine First League")
        season = Season.objects.create(tournament=tournament, name="2026/27")
        self.fixtures = []
        for i in range(2):
            match = Match.objects.create(
                home_team=self.team, away_team=self.other,
                tournament=tournament, season=season,
                start_timestamp=self.now + timedelta(days=i+1),
                status="scheduled",
            )
            self.fixtures.append(match)
            ProviderMatchLink.objects.create(
                provider=self.provider, match=match,
                external_match_id=str(16000+i),
                external_home_team_id="1170",
                external_away_team_id="1532",
                source_kickoff=match.start_timestamp, is_safe=True,
                evidence={"automated_checks_passed": True},
            )
        self.link = ProviderEntityLink.objects.create(
            provider=self.provider, entity_type="team",
            external_id="1170", external_name="Нива",
            canonical_content_type=ContentType.objects.get_for_model(Team),
            canonical_object_id=self.team.pk,
            decision="accepted", confidence=1.0,
            evidence={"automated_audit": True},
        )

    def test_real_pfl_split_surname_is_included(self):
        rows = parse_official_roster(actual_pfl_html())
        self.assertEqual(len(rows), 15)
        self.assertEqual(rows[0]["name"], "Борячук Андрій Васильович")
        self.assertEqual(rows[0]["number"], 1)
        # Same /player/view link can contain multiple separately tagged nodes.
        same_link = actual_pfl_html().replace(
            'Борячук <a href="/player/view/67000">Андрій Васильович</a>',
            '<a href="/player/view/67000"><span>Борячук</span>'
            '<span>Андрій Васильович</span></a>',
        )
        self.assertEqual(
            parse_official_roster(same_link)[0]["name"],
            "Борячук Андрій Васильович",
        )
        # Surname can be its own HTML text node, before the linked given name.
        split = actual_pfl_html().replace(
            "Футболіст: Борячук ",
            "Футболіст: <span>Борячук</span> ",
        )
        self.assertEqual(
            parse_official_roster(split)[0]["name"],
            "Борячук Андрій Васильович",
        )

    def test_player_positions_are_universal_codes_in_all_languages(self):
        for language in ("ru", "en", "uk"):
            with override(language):
                self.assertEqual(_pfl_localized_position("Півзахисник"), "MF")
                self.assertEqual(_pfl_localized_position("Воротар"), "GK")
                self.assertEqual(_pfl_localized_position("Захисник"), "DF")
                self.assertEqual(_pfl_localized_position("Нападник"), "FW")


    def test_squad_css_is_single_column_with_visible_text(self):
        css = (Path(settings.BASE_DIR) /
               "web/static/web/magicscore-premium.css").read_text()
        start = css.index("/* Team Center squad: full-width")
        end = css.index("/* ==========================================================", start)
        rules = css[start:end]
        self.assertIn("grid-template-columns: minmax(0, 1fr)", rules)
        self.assertNotIn("grid-template-columns: repeat(2,", rules)
        self.assertIn("overflow-wrap: anywhere", rules)
        self.assertIn("white-space: normal", rules)

    def test_bounded_backfill(self):
        self.assertEqual(MAX_PER_CYCLE, 8)
        self.assertLessEqual(MAX_DAILY_HTTP, 40)

    @patch("provider_data.management.commands.collect_pfl_team_rosters.urlopen")
    def test_repair_old_saved_html_offline_and_sync_same_timestamp(self, http):
        class Response:
            status = 200
            def __enter__(self): return self
            def __exit__(self, *args): return None
            def read(self, limit): return actual_pfl_html().encode()
        http.return_value = Response()
        self.assertEqual(collect(apply=True)["saved"], 1)
        self.team.refresh_from_db()
        original = self.team.raw_data["pfl_official_current_squad"]
        original_stamp = original["captured_at"]
        # Simulate the old parser output already delivered to the VPS.
        wrong = dict(original)
        wrong["players"] = [
            {**p, "name": "Андрій Васильович"}
            for p in original["players"]
        ]
        self.team.raw_data = {"pfl_official_current_squad": wrong}
        self.team.save(update_fields=["raw_data"])
        http.reset_mock()
        repaired = collect(apply=True, repair_only=True)
        self.assertEqual(repaired["http"], 0)  # Shared 72-hour cooldown
        self.assertEqual(repaired["repaired_offline"], 1)
        http.assert_not_called()
        self.team.refresh_from_db()
        updated = self.team.raw_data["pfl_official_current_squad"]
        self.assertEqual(updated["captured_at"], original_stamp)
        self.assertEqual(updated["players"][0]["name"],
                         "Борячук Андрій Васильович")

        exported = _public_roster_rows(
            Match.objects.filter(pk__in=[f.pk for f in self.fixtures]))
        self.assertEqual(exported[0]["provider"], "pfl_official")
        # VPS has same timestamp but incomplete player names:
        self.team.raw_data = {"pfl_official_current_squad": wrong}
        self.team.save(update_fields=["raw_data"])
        section = {
            "fields": ["team_id", "captured_at", "provider",
                       "external_team_id", "players"],
            "rows": exported,
        }
        self.assertEqual(_import_public_rosters(section)["updated"], 1)
        self.team.refresh_from_db()
        self.assertEqual(_pfl_registered_squad(self.team)[0]["name"],
                         "Борячук Андрій")

    @patch("provider_data.management.commands.collect_pfl_team_rosters.urlopen")
    def test_failed_html_can_be_recovered_from_raw_without_http(self, http):
        original = actual_pfl_html()
        ProviderRawSnapshot.objects.create(
            provider=self.provider, capability="player_identity",
            phase="unknown", endpoint="/team/view/1170",
            external_team_id="1170", semantic_status="error",
            payload={"html": original}, http_status=200,
            fetched_at=timezone.now(),
            collector_version="pfl_registered_roster_v2",
        )
        result = collect(apply=True, repair_only=True)
        self.assertEqual(result["http"], 0)
        self.assertEqual(result["repaired_offline"], 1)
        http.assert_not_called()
        self.team.refresh_from_db()
        self.assertEqual(
            _pfl_registered_squad(self.team)[0]["name"],
            "Борячук Андрій",
        )

    def test_second_league_both_groups_present(self):
        from provider_data.management.commands.collect_pfl_official import ENDPOINTS
        for subgroup in ("2a", "2b"):
            self.assertIn("/calendar-json/" + subgroup, ENDPOINTS)
            self.assertIn("/standing-json-tv/" + subgroup, ENDPOINTS)

    def test_parser_retains_native_player_ids_and_numbers(self):
        squad = parse_official_roster(fake_pfl_html())
        self.assertEqual(len(squad), 12)
        self.assertEqual(squad[0]["id"], "50000")
        self.assertEqual(squad[0]["number"], 1)
        self.assertEqual(squad[0]["position"], "Півзахисник")

    def test_parser_fails_closed_on_incomplete_and_duplicate_ids(self):
        with self.assertRaises(ValueError):
            parse_official_roster(fake_pfl_html(10))
        with self.assertRaises(ValueError):
            parse_official_roster(fake_pfl_html().replace(
                "/player/view/50001", "/player/view/50000"
            ))

    @patch("provider_data.management.commands.collect_pfl_team_rosters.urlopen")
    def test_provider_refusal_is_reported_and_stops_requests(self, http):
        http.side_effect = HTTPError(
            "https://pfl.ua/team/view/1170", 403, "forbidden", None, None,
        )
        result = collect(apply=True)
        self.assertEqual(result["saved"], 0)
        self.assertEqual(result["http"], 1)
        self.assertEqual(result["failure_types"], {"HTTP_403": 1})
        http.assert_called_once()
        self.assertFalse(Team.objects.get(pk=self.team.pk).raw_data)

    def test_identity_needs_two_coherent_exact_match_links(self):
        self.assertTrue(corroborated_team(self.provider, self.link))
        self.fixtures[1].home_team = self.other
        self.fixtures[1].save(update_fields=["home_team"])
        self.assertFalse(corroborated_team(self.provider, self.link))

    @patch("provider_data.management.commands.collect_pfl_team_rosters.urlopen")
    def test_full_delivery_without_auto_promoting_player_ids(self, http):
        class Response:
            status = 200
            def __enter__(self): return self
            def __exit__(self, *args): return None
            def read(self, limit): return fake_pfl_html().encode("utf-8")
        http.return_value = Response()

        result = collect(apply=True)
        self.assertEqual(result["saved"], 1)
        self.assertEqual(result["players"], 12)
        self.assertEqual(result["http"], 1)
        http.assert_called_once()
        self.team.refresh_from_db()
        squad = _pfl_registered_squad(self.team)
        self.assertEqual(len(squad), 12)
        self.assertEqual(_build_team_squad(self.team, self.fixtures[0])[0]["id"],
                         "50000")

        all_rosters = _public_roster_rows(Match.objects.filter(
            pk__in=[m.pk for m in self.fixtures]
        ))
        self.assertEqual(len(all_rosters), 1)
        self.assertEqual(all_rosters[0]["provider"], "pfl_official")

        # Emulate the VPS receiving the existing schema-v5 roster section.
        self.team.raw_data = {}
        self.team.save(update_fields=["raw_data"])
        section = {
            "fields": ["team_id", "captured_at", "provider",
                       "external_team_id", "players"],
            "rows": all_rosters,
        }
        outcome = _import_public_rosters(section)
        self.assertEqual(outcome["updated"], 1)
        self.team.refresh_from_db()
        self.assertEqual(len(_pfl_registered_squad(self.team)), 12)

    @patch("provider_data.management.commands.collect_pfl_team_rosters.urlopen")
    def test_unverified_link_cannot_trigger_http_or_public_roster(self, http):
        self.link.evidence = {}
        self.link.save(update_fields=["evidence"])
        self.assertFalse(corroborated_team(self.provider, self.link))
        self.assertEqual(collect(apply=True)["http"], 0)
        http.assert_not_called()
