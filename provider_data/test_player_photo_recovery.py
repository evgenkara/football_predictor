"""Offline recovery of first-party photos without new HTTP or ID mixing."""
from datetime import timedelta

from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from football.models import ExternalTeamId, Match, RawMatchData, Season, Team, Tournament
from predictions.services.product_sync import _public_roster_rows, _import_public_rosters
from provider_data.management.commands.collect_pfl_team_rosters import parse_official_roster
from web.services.match_center import _player_list, _build_lineup
from web.services.media import official_pfl_player_photo_url
from web.services.team_center import _build_team_squad, _pfl_registered_squad


def official_html(players=11):
    html = ["<h2>Склад команди</h2>"]
    for i in range(players):
        html.append(
            f'<div><img src="/uploads/2608/Pic{i}Abc.jpg">'
            f'<span>Іваненко{i}</span><span>Іван Іванович</span>'
            f'<span>01.05.04</span></div>'
        )
    for i in range(players):
        html.append(
            f'<div>Номер:{i+1}</div>'
            f'<div>Футболіст: <a href="/player/view/{70000+i}">'
            f'Іваненко{i} Іван Іванович</a></div>'
            '<div>Дата народження:01.05.04</div>'
            '<div>Громадянство:Україна</div>'
            '<div>Амплуа:Захисник</div>'
        )
    html.append("<h3>Матчі команди</h3>")
    return "".join(html)


class OfflinePhotoParserTests(SimpleTestCase):
    def test_pfl_photo_and_citizenship_bound_to_native_identity(self):
        rows = parse_official_roster(official_html())
        self.assertEqual(len(rows), 11)
        for i, row in enumerate(rows):
            self.assertEqual(str(row["id"]), str(70000 + i))
            self.assertEqual(row["nationality"], "ua")
            self.assertEqual(row["photo"], f"https://pfl.ua/uploads/2608/Pic{i}Abc.jpg")

    def test_pfl_only_official_image_url_allowed(self):
        self.assertEqual(
            official_pfl_player_photo_url("/uploads/2610/Portrait123.jpg"),
            "https://pfl.ua/uploads/2610/Portrait123.jpg",
        )
        self.assertIsNone(official_pfl_player_photo_url("https://example.com/uploads/2610/a.jpg"))
        self.assertIsNone(official_pfl_player_photo_url("javascript:alert(1)"))
        self.assertIsNone(official_pfl_player_photo_url("/uploads/2610/../some.jpg"))
        self.assertIsNone(official_pfl_player_photo_url("/img/profile-placeholder.png"))

    def test_do_not_guess_pfl_portrait_from_ambiguous_gallery(self):
        html = official_html().replace(
            '<img src="/uploads/2608/Pic1Abc.jpg">',
            '<img src="https://evil.test/uploads/2608/Pic1Abc.jpg">',
        )
        rows = parse_official_roster(html)
        self.assertEqual(rows[0]["photo"], "https://pfl.ua/uploads/2608/Pic0Abc.jpg")
        self.assertNotIn("photo", rows[1])

    def test_reused_generic_pfl_image_is_not_assigned_to_two_players(self):
        html = official_html().replace(
            '/uploads/2608/Pic1Abc.jpg',
            '/uploads/2608/Pic0Abc.jpg',
        )
        rows = parse_official_roster(html)
        self.assertNotIn("photo", rows[0])
        self.assertNotIn("photo", rows[1])

    def test_api_lineups_photo_fallback_not_cross_provider(self):
        rows = {"startXI": [{"player": {"id": 1452, "name": "A. Player", "number": 7}}]}
        api = _player_list(rows, "startXI", api_player_ids=True)
        bsd = _player_list(rows, "startXI")
        self.assertEqual(
            api[0]["photo"],
            "https://media.api-sports.io/football/players/1452.png",
        )
        self.assertIsNone(bsd[0]["photo"])


class PersistedProductPhotoTests(TestCase):
    def setUp(self):
        self.now = timezone.now()
        league = Tournament.objects.create(name="Verified Photo League")
        season = Season.objects.create(tournament=league, name="2026/27")
        self.team = Team.objects.create(name="Verified Home FC")
        self.other = Team.objects.create(name="Other FC")
        self.match = Match.objects.create(
            home_team=self.team, away_team=self.other,
            season=season, tournament=league, status="scheduled",
            start_timestamp=self.now + timedelta(days=2),
        )

    def test_pfl_photo_survives_roster_export_and_vps_import(self):
        players = parse_official_roster(official_html())
        self.team.raw_data = {
            "pfl_official_current_squad": {
                "provider": "pfl_official", "team_external_id": "1577",
                "captured_at": self.now.isoformat(), "identity_verified": True,
                "source": "pfl.ua/team/view", "players": players,
            }
        }
        self.team.save(update_fields=["raw_data"])
        rows = _public_roster_rows(Match.objects.filter(pk=self.match.pk))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["players"][0]["photo"],
                         "https://pfl.ua/uploads/2608/Pic0Abc.jpg")
        self.team.raw_data = {}
        self.team.save(update_fields=["raw_data"])
        result = _import_public_rosters({
            "fields": ["team_id", "captured_at", "provider", "external_team_id", "players"],
            "rows": rows,
        })
        self.assertEqual(result["updated"], 1)
        self.team.refresh_from_db()
        shown = _pfl_registered_squad(self.team)
        self.assertEqual(shown[0]["nationality_flag"], "🇺🇦")
        self.assertEqual(shown[0]["photo"], "https://pfl.ua/uploads/2608/Pic0Abc.jpg")

    def test_api_matchday_photo_survives_without_registered_roster(self):
        ExternalTeamId.objects.create(
            team=self.team, provider="api_football", external_id="109",
        )
        RawMatchData.objects.create(
            match=self.match, provider="api_football", data_type="lineups",
            data={"response": [{
                "team": {"id": 109, "name": self.team.name},
                "startXI": [{"player": {"id": 991, "name": "A. Keeper",
                                         "number": 1, "pos": "G"}}],
            }, {
                "team": {"id": 888, "name": self.other.name},
                "startXI": [{"player": {"id": 992, "name": "B. Keeper",
                                         "number": 1, "pos": "G"}}],
            }]},
        )
        squad = _build_team_squad(self.team, self.match)
        self.assertEqual(len(squad), 1)
        self.assertEqual(
            squad[0]["photo"],
            "https://media.api-sports.io/football/players/991.png",
        )
