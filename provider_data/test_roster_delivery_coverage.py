"""End-to-end roster collection selection and Product Sync photo delivery.

All tests are DB-local. No provider HTTP, production cutover or quota calls.
"""
from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from data_collector.management.commands.collect_api_football_team_squads import (
    team_candidates,
)
from football.models import ExternalTeamId, Match, Season, Team, Tournament
from predictions.services.product_sync import (
    _import_public_rosters, build_product_payload,
)
from provider_data.models import Provider, ProviderFetchRun
from web.services.team_center import _official_registered_squad


class RosterDeliveryCoverageTests(TestCase):
    def setUp(self):
        self.now = timezone.now()
        self.tournament = Tournament.objects.create(name="Roster Tests")
        self.season = Season.objects.create(
            tournament=self.tournament, name="2026/27",
        )

    def match(self, home, away, when):
        return Match.objects.create(
            home_team=home, away_team=away,
            tournament=self.tournament, season=self.season,
            start_timestamp=when, status="scheduled",
        )

    def test_old_active_club_roster_and_photo_reach_vps_payload(self):
        club = Team.objects.create(name="Active Last Month")
        rival = Team.objects.create(name="Opponent")
        self.match(club, rival, self.now - timedelta(days=35))
        ExternalTeamId.objects.create(
            team=club, provider="api_football", external_id="10001",
        )
        players = [
            {
                "id": 90000 + i, "name": f"Player {i}", "number": i,
                "position": "Defender",
                "photo": "https://untrusted.example/unsafe.png",
            }
            for i in range(1, 14)
        ]
        club.raw_data = {
            "api_football_current_squad": {
                "team_api_id": 10001,
                "captured_at": (self.now - timedelta(days=2)).isoformat(),
                "source": "api_football/players/squads",
                "players": players,
                "count": len(players),
            },
        }
        club.save(update_fields=["raw_data"])
        # Match is outside the ordinary 3-day/14-day Product Sync window.
        payload = build_product_payload(now=self.now)
        sections = payload["sections"]
        squads = sections["web.TeamRoster"]["rows"]
        row = next(r for r in squads if r["team_id"] == club.pk)
        self.assertEqual(len(row["players"]), 13)
        self.assertEqual(
            row["players"][0]["photo"],
            "https://media.api-sports.io/football/players/90001.png",
        )
        self.assertIn(
            club.pk, {r["id"] for r in sections["football.Team"]["rows"]},
        )
        self.assertIn(
            club.pk, {
                r["team_id"] for r in sections["football.ExternalTeamId"]["rows"]
            },
        )
        # Import the exact whitelisted section, then render as the site does.
        club.raw_data = {}
        club.save(update_fields=["raw_data"])
        delivered = _import_public_rosters(sections["web.TeamRoster"])
        self.assertEqual(delivered["updated"], 1)
        club.refresh_from_db()
        site_players = _official_registered_squad(club)
        self.assertEqual(len(site_players), 13)
        self.assertEqual(
            site_players[0]["photo"],
            "https://media.api-sports.io/football/players/90001.png",
        )

    def test_failed_recent_squad_request_does_not_block_other_club(self):
        a = Team.objects.create(name="Attempted")
        b = Team.objects.create(name="Still Due")
        self.match(a, b, self.now + timedelta(days=3))
        ExternalTeamId.objects.create(
            team=a, provider="api_football", external_id="801",
        )
        ExternalTeamId.objects.create(
            team=b, provider="api_football", external_id="802",
        )
        provider = Provider.objects.create(
            slug="api_football", name="API Football",
        )
        ProviderFetchRun.objects.create(
            provider=provider, capability="player_identity",
            scope_key="team_squad:801", request_count=1,
            started_at=self.now, status="failed",
        )
        ranked = team_candidates(self.now)
        self.assertEqual([row[2] for row in ranked], [802])

    def test_matchday_does_not_turn_into_registered_roster(self):
        club = Team.objects.create(name="Only Matchday")
        rival = Team.objects.create(name="Rival")
        self.match(club, rival, self.now - timedelta(days=20))
        payload = build_product_payload(now=self.now)
        self.assertNotIn(
            club.pk,
            {row["team_id"] for row in payload["sections"]["web.TeamRoster"]["rows"]},
        )
