"""Offline regression: API profiles and request-locale entity display."""
from datetime import timedelta
from unittest.mock import patch

from django.template import Context, Template
from django.test import TestCase
from django.utils import timezone
from django.utils.translation import override

from data_collector.management.commands.collect_api_football_player_nationalities import (
    _candidates, _parse, _save_player_codes, collect,
)
from football.models import ExternalTeamId, Match, Season, Team, Tournament
from predictions.services.product_sync import _public_roster_rows, _import_public_rosters
from provider_data.models import Provider, ProviderRawSnapshot
from web.services.player_nationality import country_code, nationality_flag
from web.templatetags.entity_names import localize_entity_name


class ProfileNationalityPipelineTests(TestCase):
    def setUp(self):
        self.now = timezone.now()
        league = Tournament.objects.create(name="Bundesliga")
        season = Season.objects.create(tournament=league, name="2026/27")
        self.team = Team.objects.create(name="Liverpool")
        self.away = Team.objects.create(name="Borussia Dortmund")
        self.match = Match.objects.create(
            home_team=self.team, away_team=self.away,
            season=season, tournament=league, status="scheduled",
            start_timestamp=self.now + timedelta(days=1),
        )
        ExternalTeamId.objects.create(
            team=self.team, provider="api_football", external_id="109",
        )
        self.players = [
            {"id": 11000+i, "name": f"Footballer {i}", "number": i,
             "position": "Defender", "nationality": ""}
            for i in range(11)
        ]
        self.team.raw_data = {"api_football_current_squad": {
            "team_api_id": 109,
            "source": "api_football/players/squads",
            "captured_at": self.now.isoformat(),
            "players": self.players,
        }}
        self.team.save(update_fields=["raw_data"])

    def test_profile_exact_id_and_export_to_site_with_no_stats_team(self):
        provider = Provider.objects.create(slug="api_football", name="API-Football")
        ProviderRawSnapshot.objects.create(
            provider=provider, endpoint="/players/profiles",
            capability="player_identity", semantic_status="success",
            fetched_at=self.now, external_player_id="11000",
            payload={"response": [
                {"player": {"id": 11000, "nationality": "Brazil"}},
                {"player": {"id": 99999, "nationality": "France"}},
            ]},
        )
        rows = _public_roster_rows(Match.objects.filter(pk=self.match.pk))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["players"][0]["nationality"], "br")
        self.assertEqual(rows[0]["players"][1]["nationality"], "")
        self.team.raw_data = {}
        self.team.save(update_fields=["raw_data"])
        result = _import_public_rosters({
            "fields": ["team_id", "captured_at", "provider",
                       "external_team_id", "players"],
            "rows": rows,
        })
        self.assertEqual(result["updated"], 1)
        self.team.refresh_from_db()
        self.assertEqual(
            self.team.raw_data["api_football_current_squad"]["players"][0]["nationality"],
            "br",
        )

    def test_offline_replay_of_existing_paid_team_profile_raw(self):
        provider = Provider.objects.create(
            slug="api_football", name="API-Football",
        )
        ProviderRawSnapshot.objects.create(
            provider=provider, endpoint="/players",
            external_team_id="109",
            capability="historical_player_stats",
            semantic_status="success", fetched_at=self.now,
            payload={"response": [{
                "player": {"id": 11001, "nationality": "Germany"},
                "statistics": [{"team": {"id": 109}}],
            }]},
        )
        with patch(
            "data_collector.management.commands."
            "collect_api_football_player_nationalities.ApiFootballClient",
            side_effect=AssertionError("RAW replay may not call API"),
        ):
            result = collect(apply=True, max_requests=0)
        self.assertEqual(result["status"], "RAW_REPLAY_ONLY")
        self.assertEqual(result["raw_recovered"], 1)
        self.assertEqual(result["http"], 0)
        self.team.refresh_from_db()
        self.assertEqual(
            self.team.raw_data["api_football_current_squad"]["players"][1]["nationality"],
            "de",
        )

    def test_profile_parser_does_not_accept_wrong_id_or_team(self):
        bad_stats = {"response": [
            {"player": {"id": 11000, "nationality": "France"},
             "statistics": [{"team": {"id": 888}}]},
        ]}
        codes, *_ = _parse(bad_stats, mode="team", native="109")
        self.assertEqual(codes, {})
        good_stats = {"response": [
            {"player": {"id": 11000, "nationality": "Ukraine"},
             "statistics": [{"team": {"id": 109}}]},
        ]}
        codes, *_ = _parse(good_stats, mode="team", native="109")
        self.assertEqual(codes, {"11000": "ua"})
        profile = {"response": [
            {"player": {"id": 11000, "nationality": "Brazil"}},
        ]}
        codes, *_ = _parse(
            profile, mode="profile", native="109", requested_player="11001",
        )
        self.assertEqual(codes, {})

    def test_profile_updates_only_stored_verified_native_player(self):
        self.assertEqual(
            _save_player_codes(self.team.pk, "888", {"11000": "fr"}), 0,
        )
        self.assertEqual(
            _save_player_codes(self.team.pk, "109", {
                "11000": "fr", "88888": "br"
            }), 1,
        )
        self.team.refresh_from_db()
        roster = self.team.raw_data["api_football_current_squad"]
        self.assertEqual(roster["players"][0]["nationality"], "fr")
        self.assertEqual(roster["players"][1]["nationality"], "")
        self.assertEqual(roster["captured_at"], self.now.isoformat())

    def test_dry_run_never_instantiates_network_client(self):
        with patch(
            "data_collector.management.commands."
            "collect_api_football_player_nationalities.ApiFootballClient",
            side_effect=AssertionError("No HTTP in preview"),
        ):
            state = collect(apply=False, max_requests=12)
        self.assertEqual(state["missing_players"], 11)
        self.assertEqual(state["http"], 0)
        self.assertTrue(_candidates(timezone.now()))

    def test_subdivision_nationalities_are_not_inferred_from_club(self):
        self.assertEqual(country_code("England"), "gb-eng")
        self.assertEqual(country_code("gb-eng"), "gb-eng")
        self.assertTrue(nationality_flag("gb-eng").startswith("🏴"))
        self.assertEqual(country_code("Scotland"), "gb-sct")
        self.assertEqual(country_code("Northern Ireland"), "gb-nir")
        self.assertEqual(nationality_flag("Northern Ireland"), "🇬🇧")
        self.assertTrue(nationality_flag("England").startswith("🏴"))
        self.assertEqual(nationality_flag("Bundesliga"), "")


class DisplayNameLocaleTests(TestCase):
    def test_switch_ru_uk_en_preserves_stable_canonical_name(self):
        club = Team.objects.create(name="Liverpool")
        template = Template(
            "{% load entity_names %}"
            "{{ club|team_name_i18n }} / "
            "{{ tournament|tournament_name_i18n }} / "
            "{{ player|player_name_i18n }}"
        )
        context = Context({
            "club": club, "tournament": "Bundesliga",
            "player": "Mohamed Salah",
        })
        for lang, expected in (
            ("ru", "Ливерпуль / Бундеслига / Мохамед Салах"),
            ("uk", "Ліверпуль / Бундесліга / Мохамед Салах"),
            ("en", "Liverpool / Bundesliga / Mohamed Salah"),
        ):
            with self.subTest(lang=lang), override(lang):
                self.assertEqual(template.render(context), expected)
        club.refresh_from_db()
        self.assertEqual(club.name, "Liverpool")

    def test_position_terms_are_translated_semantically_not_as_surnames(self):
        template = Template(
            "{% load entity_names %}"
            "{{ striker|player_position_i18n }} / "
            "{{ keeper|player_position_i18n }} / "
            "{{ defender|player_position_i18n }} / "
            "{{ midfielder|player_position_i18n }}"
        )
        context = Context({
            "striker": "Striker", "keeper": "GK",
            "defender": "Defender", "midfielder": "MF",
        })
        for lang, labels in (
            ("ru", "Нападающий / Вратарь / Защитник / Полузащитник"),
            ("uk", "Нападник / Воротар / Захисник / Півзахисник"),
            ("en", "Forward / Goalkeeper / Defender / Midfielder"),
        ):
            with self.subTest(lang=lang), override(lang):
                self.assertEqual(template.render(context), labels)

    def test_unknown_position_is_not_guessed(self):
        with override("ru"):
            self.assertEqual(
                Template(
                    "{% load entity_names %}{{ role|player_position_i18n }}"
                ).render(Context({"role": "Sweeper Keeper?"})),
                "Sweeper Keeper?",
            )

    def test_unreviewed_names_keep_source_spelling_without_guesswork(self):
        # The same names are used in the wider 285-test web integration gate.
        # Their original identity and fallback logo initials must survive.
        for lang in ("ru", "uk", "en"):
            with self.subTest(lang=lang), override(lang):
                for name, kind in (
                    ("Favorite City", "team"),
                    ("Long Home United", "team"),
                    ("Unrelated City", "team"),
                    ("Home Keeper", "player"),
                    ("Unknown Club 1888", "team"),
                ):
                    self.assertEqual(localize_entity_name(name, kind), name)
                self.assertEqual(
                    localize_entity_name("北京国安", "team"), "北京国安",
                )

    def test_cyrillic_to_english_romanization_preserved(self):
        with override("en"):
            self.assertEqual(
                localize_entity_name("Іван Петренко", "player"),
                "Ivan Petrenko",
            )

    def test_reviewed_names_translate_instead_of_falling_back(self):
        for lang, expected in (
            ("ru", "Ливерпуль"),
            ("uk", "Ліверпуль"),
            ("en", "Liverpool"),
        ):
            with self.subTest(lang=lang), override(lang):
                self.assertEqual(
                    localize_entity_name("Liverpool", "team"), expected,
                )
