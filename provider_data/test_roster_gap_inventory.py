"""Read-only end-to-end regression for real site/RAW club-roster gaps."""
import csv
import tempfile
from datetime import timedelta
from pathlib import Path

from django.contrib.contenttypes.models import ContentType
from django.test import TestCase
from django.utils import timezone

from football.models import Match, Season, Team, Tournament
from provider_data.models import (
    Provider, ProviderEntityLink, ProviderMatchLink, ProviderRawSnapshot,
)
from provider_data.management.commands.inventory_missing_club_rosters import (
    _classify, run_inventory,
)


class ClubRosterGapInventoryTests(TestCase):
    def setUp(self):
        self.now = timezone.now()
        self.first = Team.objects.create(name="Raw Club")
        self.second = Team.objects.create(name="Local Ready")
        self.third = Team.objects.create(name="Only Match")
        self.provider = Provider.objects.create(
            slug="pfl_official", name="PFL", is_enabled=False,
        )
        tournament = Tournament.objects.create(name="Ukrainian First League")
        season = Season.objects.create(
            tournament=tournament, name="2026/27"
        )
        for i in range(2):
            match = Match.objects.create(
                home_team=self.first, away_team=self.third,
                tournament=tournament, season=season,
                start_timestamp=self.now+timedelta(days=i+1),
                status="scheduled",
            )
            ProviderMatchLink.objects.create(
                provider=self.provider, match=match,
                external_match_id=str(i+800),
                external_home_team_id="1577",
                external_away_team_id="1001",
                source_kickoff=match.start_timestamp, is_safe=True,
                evidence={"automated_checks_passed": True},
            )
        ProviderEntityLink.objects.create(
            provider=self.provider, entity_type="team",
            external_id="1577", external_name="Raw Club",
            canonical_content_type=ContentType.objects.get_for_model(Team),
            canonical_object_id=self.first.pk,
            decision="accepted", confidence=1.0,
            evidence={"automated_audit": True},
        )
        players = []
        for j in range(12):
            players.append(
                f'<div>Номер:{j+1}</div><div>Футболіст: '
                f'Прізвище{j} <a href="/player/view/{32000+j}">'
                f'Олександр Іванович</a></div>'
                '<div>Амплуа:Захисник</div>'
            )
        html = (
            '<h3>Склад команди</h3>'
            + "".join(players)
            + '<h3>Матчі команди</h3>'
        )
        ProviderRawSnapshot.objects.create(
            provider=self.provider, capability="player_identity",
            endpoint="/team/view/1577", external_team_id="1577",
            collector_version="pfl_registered_roster_v1",
            semantic_status="success", fetched_at=self.now,
            payload={"html": html},
        )
        self.second.raw_data = {
            "pfl_official_current_squad": {
                "provider": "pfl_official",
                "team_external_id": "1234",
                "captured_at": self.now.isoformat(),
                "source": "pfl.ua/team/view",
                "identity_verified": True,
                "players": [
                    {"id": str(1000+j), "name": f"Клубний Гравець{j}",
                     "position": "Захисник"}
                    for j in range(13)
                ],
            },
        }
        self.second.save(update_fields=["raw_data"])

    def test_inventory_classifies_full_raw_and_local_ready(self):
        state = {
            "teams": [
                {"id": t.pk, "name": t.name,
                 "url": f"/team/{t.pk}/test/",
                 "registered_count": 0, "active": True}
                for t in (self.first, self.second, self.third)
            ],
        }
        snapshots_before = ProviderRawSnapshot.objects.count()
        with tempfile.TemporaryDirectory() as folder:
            summary = run_inventory(state, output_dir=folder, now=self.now)
            self.assertEqual(summary["active_missing"], 3)
            path = Path(folder) / "active_missing.csv"
            with path.open(encoding="utf-8-sig", newline="") as fp:
                rows = {int(r["team_id"]): r for r in csv.DictReader(fp)}
            self.assertEqual(
                rows[self.first.pk]["diagnosis"], "FULL_RAW_NEEDS_PROJECTION"
            )
            self.assertEqual(
                rows[self.first.pk]["raw_roster_max_players"], "12"
            )
            self.assertEqual(
                rows[self.second.pk]["diagnosis"], "READY_LOCAL_NOT_ON_SITE"
            )
            self.assertEqual(
                rows[self.third.pk]["diagnosis"],
                "NO_CURRENT_ROSTER_RAW_FOUND_180D",
            )
            self.assertTrue((Path(folder)/"pfl_missing.csv").is_file())
            self.assertTrue((Path(folder)/"summary.json").is_file())
        self.assertEqual(ProviderRawSnapshot.objects.count(), snapshots_before)

    def test_prefer_registered_state_over_raw_and_block_bad_input(self):
        diagnosis, priority = _classify(
            {"registered_count": 12}, ("", 0), [], [], {}
        )
        self.assertEqual((diagnosis, priority), ("SITE_REGISTERED", 99))
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(ValueError):
                run_inventory(
                    {"teams": [
                        {"id": 100, "registered_count": 0},
                        {"id": 100, "registered_count": 0},
                    ]},
                    output_dir=folder,
                )
