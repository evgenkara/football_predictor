"""Official PFL First/Second standings tests. No provider HTTP."""
from datetime import timedelta

from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from football.models import Match, Season, Team, Tournament
from provider_data.models import Provider, ProviderRawSnapshot
from web.management.commands.refresh_pfl_first_standings import _validate
from web.management.commands.refresh_pfl_postmatch_standings import due_divisions
from web.services.match_center import _saved_pfl_first_2026_standings


def first_payload():
    return [{
        "teamId": 100 + n, "team": f"Клуб {n}",
        "position": n, "matches": 3, "wins": 1,
        "draws": 1, "losses": 1,
        "goalsFor": 4, "goalsAgainst": 3,
        "goalDiff": 1, "points": 4,
    } for n in range(1, 17)]


class PFLFirstValidationTests(SimpleTestCase):
    def test_complete_valid_table(self):
        self.assertEqual(len(_validate(first_payload())), 16)

    def test_rejects_missing_club_duplicate_position_and_inconsistent_points(self):
        for mutate in (
            lambda a: a.pop(),
            lambda a: a[1].update(position=1),
            lambda a: a[1].update(points=10),
        ):
            rows = first_payload()
            mutate(rows)
            with self.assertRaises(CommandError):
                _validate(rows)


class PFLFirstPublishTests(TestCase):
    def setUp(self):
        self.now = timezone.now()
        self.provider = Provider.objects.create(
            slug="pfl_official", name="PFL Ukraine Official",
            is_enabled=False,
        )
        self.tournament = Tournament.objects.create(
            name="First League", country_code="UA",
        )
        self.season = Season.objects.create(
            name="2026/27", tournament=self.tournament,
        )
        home = Team.objects.create(name="First A")
        away = Team.objects.create(name="First B")
        self.match = Match.objects.create(
            tournament=self.tournament, season=self.season,
            home_team=home, away_team=away,
            start_timestamp=self.now - timedelta(hours=1),
            status="finished", home_score=1, away_score=0,
        )

    def add_snapshot(self, payload, *, fetched=None):
        return ProviderRawSnapshot.objects.create(
            provider=self.provider,
            capability="standings",
            endpoint="/standing-json-tv/1",
            semantic_status="success", http_status=200,
            fetched_at=fetched or timezone.now(), payload=payload,
        )

    def test_official_table_visible_when_complete_and_current(self):
        self.add_snapshot(first_payload())
        table = _saved_pfl_first_2026_standings(self.match)
        self.assertEqual(len(table["rows"]), 16)
        self.assertEqual(table["rows"][0]["points"], 4)
        self.assertIsNone(table["rows"][0]["team_id"])
        self.assertEqual(table["source"], "pfl_official_saved")

    def test_stale_and_partial_official_does_not_replace_existing_table(self):
        self.add_snapshot(first_payload(), fetched=self.now - timedelta(days=4))
        self.assertIsNone(_saved_pfl_first_2026_standings(self.match))
        broken = first_payload()
        broken.pop()
        self.add_snapshot(broken)
        self.assertIsNone(_saved_pfl_first_2026_standings(self.match))

    def test_canonical_finished_match_triggers_source_and_old_match_does_not(self):
        self.assertEqual(due_divisions(now=timezone.now()), {1})
        Match.objects.filter(pk=self.match.pk).update(
            updated_at=self.now - timedelta(hours=4),
        )
        self.assertEqual(due_divisions(now=timezone.now()), set())
