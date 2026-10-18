"""Priority is based on exact verified current matches and native IDs."""
import gzip
import json
from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from football.models import Match, Season, Team, Tournament
from provider_data.archive_models import (
    ProviderArchiveEntityObservation, ProviderArchiveReceipt,
    ProviderArchiveTask,
)
from provider_data.archive_plan import task_key
from provider_data.models import Provider, ProviderMatchLink
from provider_data.management.commands.prioritize_active_player_careers import (
    find_active_players,
)


class ActivePlayerCareerPriorityTests(TestCase):
    def setUp(self):
        self.now = timezone.now()
        self.api = Provider.objects.create(slug="api_football", name="API-Football")
        self.home = Team.objects.create(name="Home")
        self.away = Team.objects.create(name="Away")
        league = Tournament.objects.create(name="League")
        season = Season.objects.create(name="2026", tournament=league)
        match = Match.objects.create(
            home_team=self.home, away_team=self.away,
            tournament=league, season=season,
            start_timestamp=self.now + timedelta(days=1),
        )
        ProviderMatchLink.objects.create(
            provider=self.api, match=match, external_match_id="8001",
            external_home_team_id="101", external_away_team_id="102",
            is_verified=True, is_safe=True,
        )
        self.provider_task = ProviderArchiveTask.objects.create(
            provider=self.api, endpoint="/players/squads",
            params={"team": "101"},
            resource_kind="team", resource_id="101",
            request_hash=task_key("/players/squads", {"team": "101"}),
        )
        raw = {"response": [{
            "team": {"id": 101, "name": "Home"},
            "players": [
                {"id": 563, "name": "Player 563"},
                {"id": 782, "name": "Player 782"},
            ],
        }]}
        body = json.dumps(raw).encode()
        receipt = ProviderArchiveReceipt.objects.create(
            provider=self.api, task=self.provider_task,
            endpoint="/players/squads", params={"team": "101"},
            http_status=200, payload_json_valid=True,
            raw_body_gzip=gzip.compress(body), raw_body_size=len(body),
            raw_sha256="a" * 64, observed_at=self.now,
        )
        ProviderArchiveEntityObservation.objects.create(
            provider=self.api, receipt=receipt, entity_type="team_squad",
            external_id="101", source_pointer="/response/0",
            observed_at=self.now, data=raw["response"][0],
        )

    def task(self, pid, endpoint, params, kind, status="pending",
             priority=50, resource=None):
        return ProviderArchiveTask.objects.create(
            provider=self.api, endpoint=endpoint, params=params,
            resource_kind=kind, resource_id=str(resource or pid),
            request_hash=task_key(endpoint, params),
            status=status, priority=priority,
        )

    def test_eligible_squads_and_safe_priority_without_new_requests(self):
        active_season = self.task(563, "/players",
                                  {"id": 563, "season": self.now.year},
                                  "player_season", priority=48)
        older = self.task(563, "/players",
                          {"id": 563, "season": 2018},
                          "player_season", priority=48)
        membership = self.task(563, "/players/teams",
                               {"player": "563"}, "player")
        transfer = self.task(782, "/transfers",
                             {"player": "782"}, "player")
        outsider = self.task(999, "/players/seasons",
                             {"player": "999"}, "player")
        blocked = self.task(782, "/sidelined",
                            {"player": "782"}, "player", status="blocked")
        spoofed = self.task(999, "/trophies",
                            {"player": "999"}, "player", resource=563)

        matches, teams, sources, players = find_active_players(self.api, now=self.now)
        self.assertEqual(len(matches), 1)
        self.assertEqual(teams, {"101", "102"})
        self.assertEqual(sources, 1)
        self.assertEqual(players, {"563", "782"})

        with patch("requests.sessions.Session.request",
                   side_effect=AssertionError("Provider HTTP forbidden")):
            out = StringIO()
            call_command("prioritize_active_player_careers", stdout=out)
            self.assertIn("promotable=4", out.getvalue())
            self.assertIn("DB_WRITES=0", out.getvalue())
            self.assertEqual(ProviderArchiveTask.objects.get(pk=active_season.pk).priority, 48)

            out = StringIO()
            call_command("prioritize_active_player_careers",
                         "--apply", stdout=out)
            self.assertIn("promoted=4", out.getvalue())
            self.assertIn("NEW_TASKS=0", out.getvalue())

            again = StringIO()
            call_command("prioritize_active_player_careers",
                         "--apply", stdout=again)
            self.assertIn("promoted=0", again.getvalue())

        for task, expected in [
            (active_season, 31), (older, 38), (membership, 30),
            (transfer, 34), (outsider, 50), (blocked, 50), (spoofed, 50),
        ]:
            task.refresh_from_db()
            self.assertEqual(task.priority, expected)
        self.assertEqual(ProviderArchiveTask.objects.count(), 8)

    def test_unverified_match_never_selects_or_reprioritizes_players(self):
        ProviderMatchLink.objects.update(is_safe=False)
        self.assertEqual(find_active_players(self.api, now=self.now)[-1], set())
        task = self.task(563, "/players/seasons",
                         {"player": "563"}, "player")
        out = StringIO()
        call_command("prioritize_active_player_careers", "--apply", stdout=out)
        task.refresh_from_db()
        self.assertEqual(task.priority, 50)
        self.assertIn("players=0", out.getvalue())

    def test_ignores_stale_or_cross_team_squad(self):
        ProviderArchiveEntityObservation.objects.update(
            observed_at=self.now - timedelta(days=120),
        )
        self.assertEqual(find_active_players(self.api, now=self.now)[-1], set())
        ProviderArchiveEntityObservation.objects.update(
            observed_at=self.now, external_id="987",
        )
        self.assertEqual(find_active_players(self.api, now=self.now)[-1], set())

    def test_native_saved_fixture_works_without_any_canonical_match_link(self):
        # Local archive worktrees often have no verified ProviderMatchLink rows.
        # Use only the API-Football fixture's exact source IDs and date.
        ProviderMatchLink.objects.all().delete()
        kickoff = self.now + timedelta(days=1)
        row = {
            "fixture": {"id": 8001, "date": kickoff.isoformat()},
            "teams": {"home": {"id": 101}, "away": {"id": 102}},
        }
        params = {"date": kickoff.date().isoformat()}
        task = ProviderArchiveTask.objects.create(
            provider=self.api, endpoint="/fixtures", params=params,
            request_hash=task_key("/fixtures", params),
            resource_kind="date", resource_id=kickoff.date().isoformat(),
        )
        receipt = ProviderArchiveReceipt.objects.create(
            provider=self.api, task=task,
            endpoint="/fixtures", params=params,
            http_status=200, payload_json_valid=True,
            observed_at=self.now,
        )
        ProviderArchiveEntityObservation.objects.create(
            provider=self.api, receipt=receipt, entity_type="match",
            external_id="8001", source_pointer="/response/0",
            observed_at=self.now, data=row,
        )
        season_task = self.task(
            563, "/players",
            {"id": 563, "season": self.now.year},
            "player_season", priority=48,
        )
        links, teams, sources, players = find_active_players(
            self.api, now=self.now,
        )
        self.assertEqual(len(links), 1)
        self.assertEqual(teams, {"101", "102"})
        self.assertEqual(sources, 1)
        self.assertEqual(players, {"563", "782"})
        out = StringIO()
        with patch("requests.sessions.Session.request",
                   side_effect=AssertionError("No provider HTTP")):
            call_command("prioritize_active_player_careers",
                         "--apply", stdout=out)
        season_task.refresh_from_db()
        self.assertEqual(season_task.priority, 31)
        self.assertIn("promoted=1", out.getvalue())

    def test_raw_fixture_rejects_old_and_mismatched_native_owner(self):
        ProviderMatchLink.objects.all().delete()
        due = self.now + timedelta(days=1)
        task = ProviderArchiveTask.objects.create(
            provider=self.api, endpoint="/fixtures",
            params={"date": due.date().isoformat()},
            request_hash=task_key("/fixtures", {"date": due.date().isoformat()}),
        )
        receipt = ProviderArchiveReceipt.objects.create(
            provider=self.api, task=task, endpoint="/fixtures",
            params={"date": due.date().isoformat()},
            http_status=200, payload_json_valid=True,
            observed_at=self.now,
        )
        observation = ProviderArchiveEntityObservation.objects.create(
            provider=self.api, receipt=receipt, entity_type="match",
            external_id="8001", source_pointer="/response/0",
            observed_at=self.now, data={
                "fixture": {"id": 8888, "date": due.isoformat()},
                "teams": {"home": {"id": 101}, "away": {"id": 102}},
            },
        )
        self.assertEqual(find_active_players(self.api, now=self.now)[-1], set())
        observation.data["fixture"]["id"] = 8001
        observation.data["fixture"]["date"] = (
            self.now - timedelta(days=35)
        ).isoformat()
        observation.save(update_fields=["data"])
        self.assertEqual(find_active_players(self.api, now=self.now)[-1], set())
        observation.data["fixture"]["date"] = due.isoformat()
        observation.observed_at = self.now - timedelta(days=45)
        observation.save(update_fields=["data", "observed_at"])
        self.assertEqual(find_active_players(self.api, now=self.now)[-1], set())

    def test_restore_pre2025_seasons_from_saved_player_teams_without_http(self):
        import io
        pid = 563
        params = {"player": pid}
        task = ProviderArchiveTask.objects.create(
            provider=self.api, endpoint="/players/teams", params=params,
            resource_kind="player", resource_id=str(pid),
            request_hash=task_key("/players/teams", params),
            status="done",
        )
        receipt = ProviderArchiveReceipt.objects.create(
            provider=self.api, task=task, endpoint="/players/teams",
            params=params, http_status=200, payload_json_valid=True,
            observed_at=self.now,
        )
        ProviderArchiveEntityObservation.objects.create(
            provider=self.api, receipt=receipt,
            entity_type="player_team_history", external_id=str(pid),
            source_pointer="/response", observed_at=self.now,
            data={"player_id": pid, "teams": [
                {"team": {"id": 101, "name": "Home"},
                 "seasons": [2010, 2024, 2025, 2026, 2024]},
            ]},
        )
        # This exact old-season request has already completed; never reopen.
        existing = self.task(
            pid, "/players", {"id": pid, "season": 2010},
            "player_season", status="done",
        )
        before = ProviderArchiveTask.objects.count()
        with patch("requests.sessions.Session.request",
                   side_effect=AssertionError("No provider HTTP")):
            output = io.StringIO()
            call_command("restore_active_player_career_seasons", stdout=output)
            self.assertIn("HTTP=0 DB_WRITES=0", output.getvalue())
            self.assertEqual(ProviderArchiveTask.objects.count(), before)

            output = io.StringIO()
            call_command(
                "restore_active_player_career_seasons", "--apply",
                stdout=output,
            )
            self.assertIn("created=2", output.getvalue())
            self.assertTrue(ProviderArchiveTask.objects.filter(
                provider=self.api, endpoint="/players",
                params={"id": pid, "season": 2024},
                resource_kind="player_season", resource_id=str(pid),
                status="pending",
            ).exists())
            # The second active squad member lacks saved career history.
            self.assertTrue(ProviderArchiveTask.objects.filter(
                provider=self.api, endpoint="/players/teams",
                params={"player": 782}, resource_kind="player",
                resource_id="782",
            ).exists())
            self.assertFalse(ProviderArchiveTask.objects.filter(
                provider=self.api, endpoint="/players",
                params={"id": pid, "season": 2025},
            ).exists())
            existing.refresh_from_db()
            self.assertEqual(existing.status, "done")
            self.assertEqual(existing.priority, 50)

            output = io.StringIO()
            call_command(
                "restore_active_player_career_seasons", "--apply",
                stdout=output,
            )
            self.assertIn("created=0", output.getvalue())

    def test_restore_career_rejects_mismatched_saved_player_identity(self):
        params = {"player": 563}
        task = ProviderArchiveTask.objects.create(
            provider=self.api, endpoint="/players/teams", params=params,
            request_hash=task_key("/players/teams", params),
        )
        receipt = ProviderArchiveReceipt.objects.create(
            provider=self.api, task=task, endpoint="/players/teams",
            params=params, http_status=200, observed_at=self.now,
        )
        ProviderArchiveEntityObservation.objects.create(
            provider=self.api, receipt=receipt,
            entity_type="player_team_history", external_id="563",
            source_pointer="/response", observed_at=self.now,
            data={"player_id": 999, "teams": [
                {"team": {"id": 101}, "seasons": [2011]},
            ]},
        )
        out = StringIO()
        with patch("requests.sessions.Session.request",
                   side_effect=AssertionError("No provider HTTP")):
            call_command(
                "restore_active_player_career_seasons", "--apply",
                stdout=out,
            )
        self.assertFalse(ProviderArchiveTask.objects.filter(
            endpoint="/players", params={"id": 563, "season": 2011},
        ).exists())
        self.assertTrue(ProviderArchiveTask.objects.filter(
            endpoint="/players/teams", params={"player": 563},
        ).exists())

    def test_provider_status_is_requeued_next_utc_day_for_paid_verification(self):
        from provider_data.archive_plan import enqueue
        # An old completed static /status request used to remain done forever,
        # preventing a new verified quota baseline on the 19th UTC.
        enqueue(self.api, "/status", priority=10)
        status = ProviderArchiveTask.objects.get(
            provider=self.api, endpoint="/status",
        )
        self.assertEqual(status.refresh_seconds, 86400)
        status.status = "done"
        status.last_observed_at = self.now
        status.save(update_fields=("status", "last_observed_at"))
        enqueue(self.api, "/status", priority=10)
        status.refresh_from_db()
        self.assertEqual(status.status, "done")
        status.last_observed_at = self.now - timedelta(days=1)
        status.save(update_fields=("last_observed_at",))
        enqueue(self.api, "/status", priority=10)
        status.refresh_from_db()
        self.assertEqual(status.status, "pending")
        self.assertEqual(status.refresh_seconds, 86400)
