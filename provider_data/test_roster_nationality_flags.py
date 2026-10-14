"""One complete offline regression for nationality flags and source identity."""
from datetime import timedelta

from django.test import TestCase
from django.template.loader import render_to_string
from django.utils import timezone
from django.utils.translation import override

from football.models import ExternalTeamId, Match, Season, Team, Tournament
from predictions.services.product_sync import _import_public_rosters, _public_roster_rows
from provider_data.models import Provider, ProviderRawSnapshot
from provider_data.management.commands.collect_bsd_auxiliary import (
    squad_from_response,
)
from provider_data.management.commands.collect_pfl_team_rosters import (
    parse_official_roster,
)
from web.services.match_center import _player_list
from web.services.player_nationality import country_code, nationality_flag
from web.services.team_center import (
    _official_registered_squad, _bsd_registered_squad, _pfl_registered_squad,
)


class VerifiedNationalityFlagsTests(TestCase):
    def setUp(self):
        self.now = timezone.now()
        league = Tournament.objects.create(name="Nationality Fixture")
        season = Season.objects.create(tournament=league, name="2026/27")
        self.home = Team.objects.create(name="Home FC")
        self.away = Team.objects.create(name="Away FC")
        self.match = Match.objects.create(
            home_team=self.home, away_team=self.away,
            tournament=league, season=season,
            start_timestamp=self.now + timedelta(hours=12),
            status="scheduled",
        )

    def test_explicit_country_only_no_club_inference(self):
        self.assertEqual(country_code("Україна"), "ua")
        self.assertEqual(nationality_flag("Ukraine"), "🇺🇦")
        self.assertEqual(nationality_flag("Brazil"), "🇧🇷")
        self.assertEqual(nationality_flag("IT"), "🇮🇹")
        self.assertEqual(nationality_flag("Unknown"), "")
        self.assertTrue(nationality_flag("England").startswith("🏴"))
        self.assertEqual(nationality_flag(None), "")
        self.assertEqual(nationality_flag(""), "")

    def test_api_profiles_must_match_exact_provider_team_and_id(self):
        ExternalTeamId.objects.create(
            team=self.home, provider="api_football", external_id="109",
        )
        players = [
            {"id": 10000 + i, "name": f"Person {i}", "position": "Defender"}
            for i in range(1, 12)
        ]
        self.home.raw_data = {
            "api_football_current_squad": {
                "team_api_id": 109,
                "captured_at": self.now.isoformat(),
                "players": players,
            }
        }
        self.home.save(update_fields=["raw_data"])
        provider = Provider.objects.create(
            slug="api_football", name="API-Football",
        )
        # Most recent but another team: must NOT inject a false flag.
        ProviderRawSnapshot.objects.create(
            provider=provider,
            capability="historical_player_stats",
            endpoint="/players", external_team_id="109",
            semantic_status="success", fetched_at=self.now,
            payload={"response": [
                {"player": {"id": 10001, "nationality": "Brazil"},
                 "statistics": [{"team": {"id": 999}}]},
            ]},
        )
        ProviderRawSnapshot.objects.create(
            provider=provider,
            capability="historical_player_stats",
            endpoint="/players", external_team_id="109",
            semantic_status="success",
            fetched_at=self.now - timedelta(minutes=2),
            payload={"response": [
                {"player": {"id": 10001, "nationality": "Ukraine"},
                 "statistics": [{"team": {"id": 109}}]},
                {"player": {"id": 10002, "nationality": "France"},
                 "statistics": [{"team": {"id": 109}}]},
            ]},
        )
        section_rows = _public_roster_rows(Match.objects.filter(pk=self.match.pk))
        self.assertEqual(len(section_rows), 1)
        row = section_rows[0]
        self.assertEqual(row["players"][0]["nationality"], "ua")
        self.assertEqual(row["players"][1]["nationality"], "fr")
        self.assertEqual(row["players"][2]["nationality"], "")
        section = {
            "fields": [
                "team_id", "captured_at", "provider",
                "external_team_id", "players",
            ],
            "rows": section_rows,
        }
        # Simulate a previously synced roster with identical capture time:
        # verified nationality/photo must be added without changing the
        # original timestamp, player identity or player count.
        initial_stamp = self.home.raw_data["api_football_current_squad"]["captured_at"]
        self.assertEqual(_import_public_rosters(section)["updated"], 1)
        self.home.refresh_from_db()
        upgraded = self.home.raw_data["api_football_current_squad"]
        self.assertEqual(upgraded["captured_at"], initial_stamp)
        self.assertEqual(upgraded["players"][0]["nationality"], "ua")
        self.assertEqual(upgraded["players"][0]["id"], 10001)
        self.assertEqual(_import_public_rosters(section)["unchanged"], 1)
        # Mimic a clean VPS: the original local RAW is not on the site.
        self.home.raw_data = {}
        self.home.save(update_fields=["raw_data"])
        self.assertEqual(_import_public_rosters(section)["updated"], 1)
        self.home.refresh_from_db()
        squad = _official_registered_squad(self.home)
        self.assertEqual(len(squad), 11)
        # Team Center sorts by position/number/name, not the provider order.
        # Verify nationality against the immutable provider player ID.
        by_id = {int(player["id"]): player for player in squad}
        self.assertEqual(by_id[10001]["nationality_flag"], "🇺🇦")
        self.assertEqual(by_id[10002]["nationality_flag"], "🇫🇷")
        self.assertEqual(by_id[10003]["nationality_flag"], "")

    def test_provider_native_bsd_and_pfl_citizenship(self):
        bsd_players = [
            {"id": 6000 + i, "name": f"BSD Person {i}",
             "nationality": "Brazil" if i == 0 else None}
            for i in range(12)
        ]
        bsd = squad_from_response(
            {"players": bsd_players},
            team_external_id="404", captured_at=self.now,
        )
        self.assertEqual(bsd["players"][0]["nationality"], "br")
        self.assertEqual(bsd["players"][1]["nationality"], "")
        self.home.raw_data = {"bsd_current_squad": bsd}
        self.home.save(update_fields=["raw_data"])
        self.assertEqual(_bsd_registered_squad(self.home)[0]["nationality_flag"], "🇧🇷")
        html = '<h3>Склад команди</h3>'
        for i in range(12):
            html += (
                f'<div>Номер:{i+1}</div>'
                f'<div>Футболіст: Прізвище{i} '
                f'<a href="/player/view/{30000+i}">Олександр Іванович</a></div>'
                '<div>Громадянство: Україна</div>'
                '<div>Амплуа:Захисник</div>'
            )
        html += '<h3>Матчі команди</h3>'
        pfl = parse_official_roster(html)
        self.assertEqual(len(pfl), 12)
        self.assertTrue(all(p["nationality"] == "ua" for p in pfl))
        self.away.raw_data = {
            "pfl_official_current_squad": {
                "provider": "pfl_official",
                "team_external_id": "1577",
                "captured_at": self.now.isoformat(),
                "identity_verified": True,
                "source": "pfl.ua/team/view",
                "players": pfl,
            }
        }
        self.away.save(update_fields=["raw_data"])
        self.assertEqual(_pfl_registered_squad(self.away)[0]["nationality_flag"], "🇺🇦")

    def test_starting_subs_render_only_exact_known_flags(self):
        rows = {
            "startXI": [
                {"player": {"id": 10001, "name": "Sample Forward", "number": 9, "pos": "Striker"}},
                {"player": {"id": 10003, "name": "No Match", "number": 10, "pos": ""}},
            ],
            "substitutes": [
                {"player": {"id": 10002, "name": "Sample Goalkeeper", "number": 1, "pos": "Goalkeeper"}},
            ],
        }
        nationalities = {"10001": "ua", "10002": "fr"}
        starters = _player_list(rows, "startXI", nationalities=nationalities)
        subs = _player_list(rows, "substitutes", nationalities=nationalities)
        self.assertEqual(starters[0]["nationality_flag"], "🇺🇦")
        self.assertEqual(starters[1]["nationality_flag"], "")
        self.assertEqual(subs[0]["nationality_flag"], "🇫🇷")
        context = {
            "team_name": "Test FC",
            "lineup": {
                "team": "Test FC",
                "formation": "4-3-3",
                "start": starters,
                "subs": subs,
                "substitutions": [],
            },
        }
        for language, forward, goalkeeper in (
            ("ru", "Нападающий", "Вратарь"),
            ("uk", "Нападник", "Воротар"),
            ("en", "Forward", "Goalkeeper"),
        ):
            with self.subTest(language=language), override(language):
                html = render_to_string("web/includes/match_lineup.html", context)
                self.assertIn("🇺🇦", html)
                self.assertIn("🇫🇷", html)
                self.assertIn(forward, html)
                self.assertIn(goalkeeper, html)
        # Only HTML display is localized; verified native player identities
        # and source spelling remain unchanged in our football records.
        self.assertEqual(starters[0]["name"], "Sample Forward")
        self.assertEqual(starters[0]["pos"], "Striker")
        self.assertEqual(subs[0]["name"], "Sample Goalkeeper")
        self.assertEqual(subs[0]["pos"], "Goalkeeper")
