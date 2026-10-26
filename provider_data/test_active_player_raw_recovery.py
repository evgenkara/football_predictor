"""Bounded HTTP-free active player recovery: real new typed facts, not requests."""
import gzip
import hashlib
import json
import tempfile
from datetime import timedelta
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from football.models import Match, Season, Team, Tournament
from provider_data.archive_models import (
    ProviderArchiveEntityObservation as Observation,
    ProviderArchiveReceipt as Receipt,
    ProviderArchiveTask as Task,
)
from provider_data.archive_plan import task_key
from provider_data.management.commands.recover_active_player_raw import (
    source_player_id, valid_native_response,
)
from provider_data.models import Provider, ProviderMatchLink


class ActivePlayerSavedRawToTypedTests(TestCase):
    def setUp(self):
        self.api = Provider.objects.create(slug="api_football", name="API-Football")
        t = Tournament.objects.create(name="Recovery League")
        season = Season.objects.create(name="2026", tournament=t)
        home = Team.objects.create(name="Home")
        away = Team.objects.create(name="Away")
        match = Match.objects.create(
            home_team=home, away_team=away, tournament=t, season=season,
            start_timestamp=timezone.now() + timedelta(days=1),
        )
        ProviderMatchLink.objects.create(
            provider=self.api, match=match, external_match_id="90001",
            external_home_team_id="101", external_away_team_id="102",
            is_verified=True, is_safe=True,
        )
        params = {"team": "101"}
        source = Task.objects.create(
            provider=self.api, endpoint="/players/squads", params=params,
            request_hash=task_key("/players/squads", params),
            resource_kind="team", resource_id="101",
        )
        squad = Receipt.objects.create(
            provider=self.api, task=source, endpoint="/players/squads",
            params=params, http_status=200, payload_json_valid=True,
            observed_at=timezone.now(),
        )
        Observation.objects.create(
            provider=self.api, receipt=squad, entity_type="team_squad",
            external_id="101", source_pointer="/response/0",
            observed_at=squad.observed_at,
            data={"team": {"id": 101, "name": "Home"},
                  "players": [{"id": 563, "name": "Current Player"}]},
        )
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.checkpoint = str(Path(self.directory.name) / "active.json")

    def save(self, pid, endpoint, params, response, *, kind="player",
             echo=None, status=200, owner=None):
        # Test fixtures imitate the original wire/gzip plus request identity.
        key = task_key(endpoint, params)
        task = Task.objects.create(
            provider=self.api, endpoint=endpoint, params=params,
            request_hash=key, resource_kind=kind,
            resource_id=str(owner or pid), status="done",
        )
        raw = {
            "response": response, "parameters": (params if echo is None else echo),
        }
        body = json.dumps(raw).encode("utf-8")
        return Receipt.objects.create(
            provider=self.api, task=task, endpoint=endpoint, params=params,
            http_status=status, payload_json_valid=True,
            raw_body_gzip=gzip.compress(body), raw_body_size=len(body),
            raw_sha256=hashlib.sha256(body).hexdigest(),
            observed_at=timezone.now(),
        )

    def run_command(self, *, apply=False, maximum=500):
        out = StringIO()
        args = ["--max-players", "10", "--max-receipts", str(maximum),
                "--checkpoint-file", self.checkpoint]
        if apply:
            args.insert(0, "--apply")
        with patch("requests.sessions.Session.request",
                   side_effect=AssertionError("Provider HTTP forbidden")):
            call_command("recover_active_player_raw", *args, stdout=out)
        return out.getvalue()

    def test_recovers_real_season_and_membership_without_http_or_queue_changes(self):
        player = {"id": 563, "name": "Current Player"}
        season = {"player": player, "statistics": [{
            "team": {"id": 101, "name": "Home"},
            "league": {"id": 42, "season": 2026, "name": "League"},
            "games": {"appearences": 25, "minutes": 2100},
        }]}
        self.save(563, "/players", {"id": 563, "season": 2026},
                  [season], kind="player_season")
        self.save(563, "/players/teams", {"player": 563}, [{
            "team": {"id": 101, "name": "Home"}, "seasons": [2025, 2026],
        }])
        original_tasks = Task.objects.count()
        self.assertIn("DB_WRITES=0", self.run_command())
        self.assertEqual(Observation.objects.filter(entity_type="player").count(), 0)

        report = self.run_command(apply=True)
        self.assertIn("typed_new=2", report)
        self.assertIn("players_new_typed=1", report)
        self.assertIn("season_league_club_keys_in_new_rows=1", report)
        self.assertIn("PRODUCT_SYNC_ACK=NOT_CLAIMED", report)
        self.assertEqual(Task.objects.count(), original_tasks)
        self.assertEqual(Observation.objects.filter(
            entity_type="player", external_id="563",
        ).count(), 1)
        self.assertEqual(Observation.objects.filter(
            entity_type="player_team_history", external_id="563",
        ).count(), 1)
        self.assertIn("typed_new=0", self.run_command(apply=True))
        self.assertEqual(Task.objects.count(), original_tasks)

    def test_foreign_echo_and_foreign_player_never_enter_typed_table(self):
        self.save(563, "/players", {"id": 563, "season": 2026}, [{
            "player": {"id": 999, "name": "Foreign"},
            "statistics": [],
        }], kind="player_season")
        self.save(563, "/players/teams", {"player": 563}, [{
            "team": {"id": 101}, "seasons": [2018],
        }], echo={"player": 999})
        report = self.run_command(apply=True)
        self.assertIn("rejected=2", report)
        self.assertEqual(Observation.objects.filter(
            entity_type__in=("player", "player_team_history"),
        ).count(), 0)

    def test_request_owner_spoof_and_failed_receipt_excluded(self):
        first = self.save(563, "/players", {"id": 563, "season": 2025}, [{
            "player": {"id": 563, "name": "Current Player"},
            "statistics": [],
        }], kind="player_season", owner=999)
        self.assertIsNone(source_player_id(first))
        self.save(563, "/players/teams", {"player": 563}, [{
            "team": {"id": 101}, "seasons": [2020],
        }], status=429)
        report = self.run_command(apply=True)
        self.assertIn("processed=0", report)
        self.assertEqual(Observation.objects.filter(
            entity_type="player_team_history",
        ).count(), 0)

    def test_checkpoint_advances_over_empty_response_then_recovers_older_raw(self):
        self.save(563, "/players/teams", {"player": 563}, [{
            "team": {"id": 101, "name": "Home"}, "seasons": [2023],
        }])
        self.save(563, "/players/profiles", {"player": 563}, [])
        first = self.run_command(apply=True, maximum=1)
        self.assertIn("typed_new=0", first)
        second = self.run_command(apply=True, maximum=1)
        self.assertIn("typed_new=1", second)
        self.assertEqual(Observation.objects.filter(
            entity_type="player_team_history",
        ).count(), 1)

    def test_corrupt_checkpoint_fails_before_database_writes(self):
        Path(self.checkpoint).write_text('{"version":1,"before_id":9999999999}')
        with self.assertRaises(Exception):
            self.run_command(apply=True)
        self.assertFalse(Observation.objects.filter(entity_type="player").exists())
