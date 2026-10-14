"""Official PFL registered-roster end-to-end regression; zero external HTTP."""
from datetime import timedelta
from unittest.mock import patch

from django.contrib.contenttypes.models import ContentType
from django.test import TestCase
from django.utils import timezone

from football.models import Match, Season, Team, Tournament
from provider_data.models import Provider, ProviderEntityLink, ProviderMatchLink
from provider_data.management.commands.collect_pfl_team_rosters import (
    collect, corroborated_team, parse_official_roster,
)
from predictions.services.product_sync import (
    _import_public_rosters, _public_roster_rows,
)
from web.services.team_center import _pfl_registered_squad, _build_team_squad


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
