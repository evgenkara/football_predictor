"""Priority is based on exact verified current matches and native IDs."""
import gzip
import json
from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from football.models import ExternalMatchId, Match, RawMatchData, Season, Team, Tournament
from provider_data.archive_models import (
    ProviderArchiveEntityObservation, ProviderArchiveReceipt,
    ProviderArchiveTask,
)
from provider_data.archive_plan import task_key
from provider_data.models import Provider, ProviderMatchLink
from provider_data.management.commands.prioritize_active_player_careers import (
    find_active_players, _recent_raw_fixture_rows,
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

    def test_scoped_calendar_owns_near_fixture_even_when_old_archive_crowds_scan(self):
        # User scenario: successful /fixtures?date 200 and indexed
        # next-48h match, but millions of newer archive observations
        # can evict it from the last-8000 generic scan.
        kickoff = self.now + timedelta(hours=2)
        day = kickoff.date().isoformat()
        task = ProviderArchiveTask.objects.create(
            provider=self.api, endpoint="/fixtures",
            params={"date": day},
            resource_kind="date", resource_id=day,
            request_hash=task_key("/fixtures", {"date": day}),
            status="pending",
        )
        receipt = ProviderArchiveReceipt.objects.create(
            provider=self.api, task=task, endpoint="/fixtures",
            params=task.params, http_status=200,
            payload_json_valid=True,
            observed_at=self.now - timedelta(hours=1),
        )
        event = {
            "fixture": {"id": 9002, "date": kickoff.isoformat()},
            "teams": {"home": {"id": 101}, "away": {"id": 102}},
        }
        ProviderArchiveEntityObservation.objects.create(
            provider=self.api, receipt=receipt, entity_type="match",
            external_id="9002", source_pointer="/response/0",
            observed_at=receipt.observed_at, data=event,
        )
        # Deliberately zero entries allowed from the generic scan.
        # The date-scoped successful receipt must still be sufficient.
        rows = _recent_raw_fixture_rows(
            self.api, now=self.now, max_links=1, scan_limit=0,
        )
        self.assertEqual([row["external_match_id"] for row in rows], ["9002"])
        selected, _, sources, players = find_active_players(
            self.api, now=self.now, max_links=1,
        )
        self.assertEqual([row["external_match_id"] for row in selected], ["9002"])
        self.assertEqual(sources, 1)
        self.assertEqual(players, {"563", "782"})
        self.assertEqual(task.status, "pending")

    def test_latest_calendar_snapshot_prevents_old_fixture_resurrection(self):
        kickoff = self.now + timedelta(hours=2)
        day = kickoff.date().isoformat()
        task = ProviderArchiveTask.objects.create(
            provider=self.api, endpoint="/fixtures",
            params={"date": day}, resource_kind="date", resource_id=day,
            request_hash=task_key("/fixtures", {"date": day}),
        )
        for native, hours in ((9003, 2), (9002, 1)):
            observed = self.now - timedelta(hours=hours)
            receipt = ProviderArchiveReceipt.objects.create(
                provider=self.api, task=task, endpoint="/fixtures",
                params=task.params, http_status=200,
                payload_json_valid=True, observed_at=observed,
            )
            ProviderArchiveEntityObservation.objects.create(
                provider=self.api, receipt=receipt, entity_type="match",
                external_id=str(native), source_pointer="/response/0",
                observed_at=observed, data={
                    "fixture": {"id": native, "date": kickoff.isoformat()},
                    "teams": {"home": {"id": 101}, "away": {"id": 102}},
                },
            )
        rows = _recent_raw_fixture_rows(
            self.api, now=self.now, max_links=5, scan_limit=100,
        )
        self.assertEqual([row["external_match_id"] for row in rows], ["9002"])

    def test_scoped_calendar_rejects_cross_fixture_native_identity(self):
        ProviderMatchLink.objects.all().delete()
        kickoff = self.now + timedelta(hours=2)
        day = kickoff.date().isoformat()
        task = ProviderArchiveTask.objects.create(
            provider=self.api, endpoint="/fixtures",
            params={"date": day}, resource_kind="date", resource_id=day,
            request_hash=task_key("/fixtures", {"date": day}),
        )
        receipt = ProviderArchiveReceipt.objects.create(
            provider=self.api, task=task, endpoint="/fixtures",
            params=task.params, http_status=200,
            payload_json_valid=True, observed_at=self.now,
        )
        ProviderArchiveEntityObservation.objects.create(
            provider=self.api, receipt=receipt, entity_type="match",
            external_id="9002", source_pointer="/response/0",
            observed_at=self.now, data={
                "fixture": {"id": 9999, "date": kickoff.isoformat()},
                "teams": {"home": {"id": 101}, "away": {"id": 102}},
            },
        )
        self.assertEqual(
            _recent_raw_fixture_rows(
                self.api, now=self.now, max_links=3, scan_limit=0,
            ), [],
        )
        self.assertEqual(
            find_active_players(self.api, now=self.now, max_links=3)[-1],
            set(),
        )

    def test_future_fixture_beats_recent_past_when_match_cap_is_full(self):
        original = Match.objects.get(
            home_team=self.home, away_team=self.away,
            start_timestamp__gte=self.now,
        )
        for fid, minutes in (("8010", -120), ("8011", -30)):
            m = Match.objects.create(
                tournament=original.tournament, season=original.season,
                home_team=self.home, away_team=self.away,
                start_timestamp=self.now + timedelta(minutes=minutes),
            )
            ProviderMatchLink.objects.create(
                provider=self.api, match=m, external_match_id=fid,
                external_home_team_id="101", external_away_team_id="102",
                is_safe=True, is_verified=True,
            )
        selected, _, _, players = find_active_players(
            self.api, now=self.now, max_links=2,
        )
        self.assertEqual(
            {row["external_match_id"] for row in selected},
            {"8001", "8011"},
        )
        self.assertEqual(players, {"563", "782"})

    def test_raw_upcoming_fixture_competes_with_full_canonical_cap(self):
        task = ProviderArchiveTask.objects.create(
            provider=self.api, endpoint="/fixtures",
            params={"date": self.now.date().isoformat()},
            resource_kind="date", resource_id=self.now.date().isoformat(),
            request_hash=task_key(
                "/fixtures", {"date": self.now.date().isoformat()},
            ),
        )
        source = {
            "fixture": {
                "id": 9001,
                "date": (self.now + timedelta(hours=2)).isoformat(),
            },
            "teams": {"home": {"id": 201}, "away": {"id": 202}},
        }
        body = json.dumps({"response": [source]}).encode()
        receipt = ProviderArchiveReceipt.objects.create(
            provider=self.api, task=task, endpoint="/fixtures",
            params=task.params, http_status=200, payload_json_valid=True,
            raw_body_gzip=gzip.compress(body), raw_body_size=len(body),
            raw_sha256="b" * 64, observed_at=self.now,
        )
        ProviderArchiveEntityObservation.objects.create(
            provider=self.api, receipt=receipt, entity_type="match",
            external_id="9001", source_pointer="/response/0",
            observed_at=self.now, data=source,
        )
        selected, teams, _, _ = find_active_players(
            self.api, now=self.now, max_links=1,
        )
        self.assertEqual(
            [row["external_match_id"] for row in selected], ["9001"],
        )
        self.assertEqual(teams, {"201", "202"})

    def test_todays_team_squad_wins_player_cap_over_recently_seen_future_club(self):
        canonical = Match.objects.get(
            home_team=self.home, away_team=self.away,
            start_timestamp__gte=self.now,
        )
        near = Match.objects.create(
            tournament=canonical.tournament, season=canonical.season,
            home_team=self.home, away_team=self.away,
            start_timestamp=self.now + timedelta(hours=2),
        )
        ProviderMatchLink.objects.create(
            provider=self.api, match=near, external_match_id="8012",
            external_home_team_id="201", external_away_team_id="202",
            is_safe=True, is_verified=True,
        )
        task = ProviderArchiveTask.objects.create(
            provider=self.api, endpoint="/players/squads",
            params={"team": 201}, resource_kind="team", resource_id="201",
            request_hash=task_key("/players/squads", {"team": 201}),
        )
        source = {
            "team": {"id": 201, "name": "Near"},
            "players": [{"id": 999, "name": "Near-match Player"}],
        }
        body = json.dumps({"response": [source]}).encode()
        receipt = ProviderArchiveReceipt.objects.create(
            provider=self.api, task=task, endpoint="/players/squads",
            params=task.params, http_status=200, payload_json_valid=True,
            raw_body_gzip=gzip.compress(body), raw_body_size=len(body),
            raw_sha256="c" * 64,
            observed_at=self.now - timedelta(minutes=10),
        )
        ProviderArchiveEntityObservation.objects.create(
            provider=self.api, receipt=receipt, entity_type="team_squad",
            external_id="201", source_pointer="/response/0",
            observed_at=self.now - timedelta(minutes=10), data=source,
        )
        selected, teams, sources, players = find_active_players(
            self.api, now=self.now, max_links=2, max_players=1,
        )
        self.assertEqual(selected[0]["external_match_id"], "8012")
        self.assertEqual(sources, 1)
        self.assertEqual(players, {"999"})

    def test_balanced_cohort_includes_later_match_team_before_squad_depth(self):
        first = Match.objects.get(home_team=self.home, away_team=self.away)
        later = Match.objects.create(
            tournament=first.tournament, season=first.season,
            home_team=self.home, away_team=self.away,
            start_timestamp=self.now + timedelta(days=1, hours=2),
        )
        ProviderMatchLink.objects.create(
            provider=self.api, match=later, external_match_id="8002",
            external_home_team_id="201", external_away_team_id="202",
            is_verified=True, is_safe=True,
        )
        task = ProviderArchiveTask.objects.create(
            provider=self.api, endpoint="/players/squads",
            params={"team": 201}, resource_kind="team", resource_id="201",
            request_hash=task_key("/players/squads", {"team": 201}),
        )
        content = {"team": {"id": 201, "name": "Later"},
                   "players": [{"id": 999, "name": "Later-match player"}]}
        receipt = ProviderArchiveReceipt.objects.create(
            provider=self.api, task=task, endpoint="/players/squads",
            params=task.params, http_status=200, observed_at=self.now,
        )
        ProviderArchiveEntityObservation.objects.create(
            provider=self.api, receipt=receipt, entity_type="team_squad",
            external_id="201", source_pointer="/response/0",
            observed_at=self.now, data=content,
        )
        kwargs = dict(now=self.now, max_links=2, max_squads=100,
                      max_players=2, horizon_hours=48)
        _, _, _, old_players = find_active_players(self.api, **kwargs)
        _, _, _, balanced = find_active_players(
            self.api, **kwargs, balance_across_teams=True,
        )
        self.assertEqual(old_players, {"563", "782"})
        self.assertEqual(balanced, {"563", "999"})

    def test_focused_upcoming_creates_only_missing_squad_and_promotes_profiles(self):
        profile = self.task(
            563, "/players/profiles", {"player": "563"},
            "player", priority=50,
        )
        current = self.task(
            563, "/players", {"id": 563, "season": self.now.year},
            "player_season", priority=50,
        )
        old = self.task(
            563, "/players", {"id": 563, "season": 2018},
            "player_season", priority=50,
        )
        other = self.task(
            999, "/players/profiles", {"player": "999"},
            "player", priority=50,
        )
        transfer = self.task(
            563, "/transfers", {"player": "563"},
            "player", priority=50,
        )
        existing_count = ProviderArchiveTask.objects.count()
        with patch("requests.sessions.Session.request",
                   side_effect=AssertionError("HTTP forbidden")):
            out = StringIO()
            call_command(
                "focus_upcoming_player_careers", "--hours", "48",
                "--max-new-squads", "1", stdout=out,
            )
            self.assertIn('"new_squad_tasks_planned": 1', out.getvalue())
            self.assertIn('"promotable": 3', out.getvalue())
            self.assertIn('"historical_seasons_promotable": 1', out.getvalue())
            self.assertIn('"db_writes": 0', out.getvalue())
            self.assertEqual(ProviderArchiveTask.objects.count(), existing_count)
            profile.refresh_from_db()
            self.assertEqual(profile.priority, 50)

            applied = StringIO()
            call_command(
                "focus_upcoming_player_careers", "--apply", "--hours", "48",
                "--max-new-squads", "1", stdout=applied,
            )
            self.assertIn('"promoted": 3', applied.getvalue())
            self.assertIn('"created": 1', applied.getvalue())

            again = StringIO()
            call_command(
                "focus_upcoming_player_careers", "--apply", "--hours", "48",
                "--max-new-squads", "1", stdout=again,
            )
            self.assertIn('"promoted": 0', again.getvalue())
            self.assertIn('"created": 0', again.getvalue())

        for task, priority in ((profile, 23), (current, 27),
                               (old, 29), (other, 50), (transfer, 50)):
            task.refresh_from_db()
            self.assertEqual(task.priority, priority)
        squad = ProviderArchiveTask.objects.get(
            provider=self.api, endpoint="/players/squads",
            resource_id="102",
        )
        self.assertEqual(squad.params, {"team": 102})
        self.assertEqual(squad.priority, 21)
        self.assertEqual(ProviderArchiveTask.objects.count(), existing_count + 1)


    def test_full_matchday_career_seeds_all_verified_years_not_just_current(self):
        """A known club history cannot suppress independent season discovery."""
        history_task = self.task(
            563, "/players/teams", {"player": 563}, "player", status="done",
        )
        payload = {
            "parameters": {"player": "563"},
            "response": [{
                "team": {"id": 101, "name": "Home"},
                "seasons": [2018, 2024, self.now.year - 1, self.now.year],
            }],
        }
        content = json.dumps(payload).encode()
        receipt = ProviderArchiveReceipt.objects.create(
            provider=self.api, task=history_task, endpoint="/players/teams",
            params=history_task.params, http_status=200,
            payload_json_valid=True, raw_body_gzip=gzip.compress(content),
            raw_body_size=len(content), raw_sha256="b" * 64,
            observed_at=self.now,
        )
        ProviderArchiveEntityObservation.objects.create(
            provider=self.api, receipt=receipt,
            entity_type="player_team_history", external_id="563",
            source_pointer="/response", observed_at=self.now,
            data={"player_id": 563, "teams": payload["response"]},
        )
        other = self.task(
            999, "/players", {"id": 999, "season": 2018},
            "player_season", priority=50,
        )
        count = ProviderArchiveTask.objects.count()
        args = (
            "--focus-matchdays", "--complete-current-career",
            "--max-players", "10", "--max-tasks", "200",
        )
        with patch("requests.sessions.Session.request",
                   side_effect=AssertionError("No provider HTTP")):
            preview = StringIO()
            call_command("restore_active_player_career_seasons",
                         *args, stdout=preview)
            self.assertIn("HTTP=0 DB_WRITES=0", preview.getvalue())
            self.assertEqual(ProviderArchiveTask.objects.count(), count)
            apply = StringIO()
            call_command("restore_active_player_career_seasons",
                         *args, "--apply", stdout=apply)
            self.assertIn("HTTP=0 QUOTA_DEBITS=0", apply.getvalue())
            again = StringIO()
            call_command("restore_active_player_career_seasons",
                         *args, "--apply", stdout=again)
            self.assertIn("created=0", again.getvalue())
        self.assertEqual(
            ProviderArchiveTask.objects.get(
                provider=self.api, endpoint="/players/seasons",
                params={"player": 563},
            ).priority, 26,
        )
        by_year = {
            task.params["season"]: task.priority
            for task in ProviderArchiveTask.objects.filter(
                provider=self.api, endpoint="/players",
                resource_id="563", resource_kind="player_season",
            )
        }
        self.assertEqual(by_year, {
            2018: 29, 2024: 29, self.now.year - 1: 27,
            self.now.year: 27,
        })
        other.refresh_from_db()
        self.assertEqual(other.priority, 50)


    def test_full_career_uses_saved_seasons_not_only_partial_club_history(self):
        """An independent source-confirmed 2012 season is not lost."""
        club_task = self.task(
            563, "/players/teams", {"player": 563}, "player", status="done",
        )
        club_payload = {"parameters": {"player": "563"}, "response": [{
            "team": {"id": 101, "name": "Home"},
            "seasons": [2025, 2026],
        }]}
        club_bytes = json.dumps(club_payload).encode()
        club_receipt = ProviderArchiveReceipt.objects.create(
            provider=self.api, task=club_task, endpoint="/players/teams",
            params=club_task.params, http_status=200,
            payload_json_valid=True, raw_body_gzip=gzip.compress(club_bytes),
            raw_body_size=len(club_bytes), raw_sha256="b" * 64,
            observed_at=self.now,
        )
        ProviderArchiveEntityObservation.objects.create(
            provider=self.api, receipt=club_receipt,
            entity_type="player_team_history", external_id="563",
            source_pointer="/response", observed_at=self.now,
            data={"player_id": 563, "teams": club_payload["response"]},
        )
        seasons_task = self.task(
            563, "/players/seasons", {"player": 563}, "player", status="done",
        )
        seasons_payload = {
            "parameters": {"player": "563"},
            "response": [2012, 2024, 2025, 2026],
        }
        season_bytes = json.dumps(seasons_payload).encode()
        ProviderArchiveReceipt.objects.create(
            provider=self.api, task=seasons_task, endpoint="/players/seasons",
            params=seasons_task.params, http_status=200,
            payload_json_valid=True, raw_body_gzip=gzip.compress(season_bytes),
            raw_body_size=len(season_bytes), raw_sha256="c" * 64,
            observed_at=self.now,
        )
        with patch("requests.sessions.Session.request",
                   side_effect=AssertionError("Provider HTTP forbidden")):
            call_command(
                "restore_active_player_career_seasons",
                "--focus-matchdays", "--complete-current-career",
                "--max-players", "10", "--max-tasks", "200",
                "--apply", stdout=StringIO(),
            )
        years = set(ProviderArchiveTask.objects.filter(
            provider=self.api, endpoint="/players", resource_id="563",
            resource_kind="player_season",
        ).values_list("params__season", flat=True))
        self.assertEqual(years, {2012, 2024, 2025, 2026})

    def test_focused_career_expansion_seeds_every_verified_year(self):
        from provider_data.archive_plan import expand

        parent = self.task(
            563, "/players/teams", {"player": 563}, "player",
            priority=25, status="done",
        )
        raw = {
            "parameters": {"player": "563"},
            "response": [{
                "team": {"id": 101, "name": "Home", "national": False},
                "seasons": [2018, 2021, self.now.year - 1, self.now.year],
            }],
        }
        already = self.task(
            563, "/players", {"id": 563, "season": 2018},
            "player_season", priority=48,
        )
        with patch("requests.sessions.Session.request",
                   side_effect=AssertionError("Provider HTTP forbidden")):
            self.assertEqual(expand(self.api, parent, raw), 5)
        already.refresh_from_db()
        self.assertEqual(already.priority, 29)
        seasons = ProviderArchiveTask.objects.filter(
            provider=self.api, endpoint="/players",
            resource_kind="player_season", resource_id="563",
        ).values_list("params", "priority")
        self.assertEqual(
            {row["season"]: priority for row, priority in seasons},
            {2018: 29, 2021: 29, self.now.year - 1: 29,
             self.now.year: 29},
        )
        self.assertEqual(parent.status, "done")

    def test_focused_career_does_not_promote_future_or_foreign_year(self):
        future = self.task(
            563, "/players", {"id": 563, "season": self.now.year + 1},
            "player_season", priority=50,
        )
        wrong_owner = self.task(
            999, "/players", {"id": 999, "season": 2018},
            "player_season", priority=50, resource=563,
        )
        valid = self.task(
            563, "/players", {"id": 563, "season": 2018},
            "player_season", priority=50,
        )
        with patch("requests.sessions.Session.request",
                   side_effect=AssertionError("Provider HTTP forbidden")):
            out = StringIO()
            call_command("focus_upcoming_player_careers", "--apply",
                         "--max-new-squads", "0", stdout=out)
            self.assertIn('"historical_seasons_promotable": 1', out.getvalue())
        for task, expected in ((future, 50), (wrong_owner, 50), (valid, 29)):
            task.refresh_from_db()
            self.assertEqual(task.priority, expected)

    def test_focused_bulk_pages_repair_only_exact_imminent_team_owner(self):
        # Existing page-2 tasks were born without resource_id; they cannot
        # consume the paid player quota even though the query is valid.
        current_year = self.now.year
        native = 101
        valid = self.task(
            native, "/players",
            {"team": native, "season": current_year, "page": 1},
            "team_season", priority=48,
        )
        orphan_params = {"team": native, "season": current_year, "page": 2}
        orphan = ProviderArchiveTask.objects.create(
            provider=self.api, endpoint="/players",
            params=orphan_params, resource_kind="team_season",
            resource_id="", priority=48,
            request_hash=task_key("/players", orphan_params),
        )
        other = self.task(
            999, "/players",
            {"team": 999, "season": current_year, "page": 2},
            "team_season", priority=48,
        )
        with patch("requests.sessions.Session.request",
                   side_effect=AssertionError("No provider HTTP")):
            out = StringIO()
            call_command("focus_upcoming_player_careers", "--hours", "48",
                         "--max-new-squads", "0", "--apply", stdout=out)
        self.assertIn('"bulk_team_season_promotable": 1', out.getvalue())
        self.assertIn('"bulk_page_owners_repaired": 1', out.getvalue())
        for task, owner, priority in (
            (valid, "101", 28), (orphan, "101", 28),
            (other, "999", 48),
        ):
            task.refresh_from_db()
            self.assertEqual(task.resource_id, owner)
            self.assertEqual(task.priority, priority)
        from data_collector.api_football.paid_quota_policy import classify_task
        self.assertEqual(classify_task(orphan), "player")


    def test_oct29_saved_lineups_recover_past_match_and_seed_missing_careers(self):
        """Regression: exact native 2026-10-29 player cards must not be lost."""
        from datetime import datetime, timezone as utc
        from provider_data.management.commands.focus_upcoming_player_careers import (
            focus_upcoming_player_careers,
        )

        as_of = datetime(2026, 10, 30, 0, 15, tzinfo=utc.utc)
        kicked = datetime(2026, 10, 29, 17, 0, tzinfo=utc.utc)
        base = Match.objects.get(
            home_team=self.home, away_team=self.away,
            start_timestamp__gte=self.now,
        )
        past = Match.objects.create(
            home_team=self.home, away_team=self.away,
            tournament=base.tournament, season=base.season,
            start_timestamp=kicked,
        )
        ExternalMatchId.objects.create(
            provider="api_football", match=past, external_id="9009",
        )
        date = kicked.date().isoformat()
        calendar_task = ProviderArchiveTask.objects.create(
            provider=self.api, endpoint="/fixtures",
            params={"date": date}, resource_kind="legacy_calendar",
            resource_id="",
            request_hash=task_key("/fixtures", {"date": date}),
        )
        calendar = ProviderArchiveReceipt.objects.create(
            provider=self.api, task=calendar_task, endpoint="/fixtures",
            params=calendar_task.params, http_status=200,
            payload_json_valid=True, observed_at=kicked - timedelta(hours=4),
        )
        ProviderArchiveEntityObservation.objects.create(
            provider=self.api, receipt=calendar, entity_type="match",
            external_id="9009", source_pointer="/response/0",
            observed_at=calendar.observed_at,
            data={
                "fixture": {"id": 9009, "date": kicked.isoformat()},
                "teams": {"home": {"id": 101}, "away": {"id": 102}},
            },
        )
        RawMatchData.objects.create(
            match=past, provider="api_football", data_type="lineups",
            data={
                "parameters": {"fixture": "9009"},
                "response": [{
                    "team": {"id": 101},
                    "startXI": [{
                        "player": {"id": 9988, "name": "Past match player"},
                    }],
                    "substitutes": [],
                }],
            },
        )
        # A blocked response must never be automatically retried or reopened.
        blocked = self.task(
            9988, "/players/teams", {"player": 9988},
            "player", status="blocked", priority=50,
        )
        kwargs = dict(
            now=as_of, hours=6, past_hours=48, max_players=1,
            max_new_player_tasks=12, max_new_squads=0,
        )
        with patch("requests.sessions.Session.request",
                   side_effect=AssertionError("Provider HTTP forbidden")):
            preview = focus_upcoming_player_careers(**kwargs)
            self.assertEqual(preview["retrospective_matches"], 1)
            self.assertEqual(preview["legacy_lineup_player_ids"], 1)
            self.assertEqual(preview["player_ids"], 1)
            self.assertEqual(preview["match_days_kyiv"]["2026-10-29"], 1)
            self.assertGreaterEqual(preview["new_player_tasks_planned"], 2)
            self.assertEqual(preview["db_writes"], 0)
            self.assertFalse(ProviderArchiveTask.objects.filter(
                provider=self.api, endpoint="/players/seasons",
                resource_id="9988",
            ).exists())
            applied = focus_upcoming_player_careers(apply=True, **kwargs)
            self.assertGreaterEqual(applied["player_tasks_created"], 2)
            self.assertEqual(
                ProviderArchiveTask.objects.filter(
                    provider=self.api, resource_id="9988",
                    status="pending", endpoint__in=(
                        "/players/seasons", "/players/profiles",
                    ),
                ).count(), 2,
            )
            again = focus_upcoming_player_careers(apply=True, **kwargs)
            self.assertEqual(again["player_tasks_created"], 0)
        blocked.refresh_from_db()
        self.assertEqual((blocked.status, blocked.priority), ("blocked", 50))


    def test_raw_calendar_cap_preserves_recent_matchday_when_future_is_full(self):
        from datetime import datetime, timezone as utc
        as_of = datetime(2026, 10, 30, 0, 15, tzinfo=utc.utc)
        for day, offsets in (("2026-10-30", [1, 2, 3, 4, 5]),
                             ("2026-10-29", [-8])):
            task = ProviderArchiveTask.objects.create(
                provider=self.api, endpoint="/fixtures",
                params={"date": day}, resource_kind="legacy_calendar",
                resource_id="", request_hash=task_key(
                    "/fixtures", {"date": day},
                ),
            )
            receipt = ProviderArchiveReceipt.objects.create(
                provider=self.api, task=task, endpoint="/fixtures",
                params={"date": day}, http_status=200,
                payload_json_valid=True,
                observed_at=as_of - timedelta(hours=10),
            )
            for i, hours in enumerate(offsets):
                native = 9200 + hours + 20
                kick = as_of + timedelta(hours=hours)
                ProviderArchiveEntityObservation.objects.create(
                    provider=self.api, receipt=receipt, entity_type="match",
                    external_id=str(native), source_pointer=f"/response/{i}",
                    observed_at=receipt.observed_at,
                    data={
                        "fixture": {"id": native, "date": kick.isoformat()},
                        "teams": {
                            "home": {"id": 101}, "away": {"id": 102},
                        },
                    },
                )
        selected = _recent_raw_fixture_rows(
            self.api, now=as_of, max_links=4, horizon_hours=24,
            past_hours=24,
        )
        self.assertEqual(len(selected), 4)
        self.assertEqual(
            sum(row["match__start_timestamp"] < as_of for row in selected), 1,
        )

    def test_focus_past_window_excludes_old_fixture_without_requeue(self):
        from datetime import datetime, timezone as utc
        from provider_data.management.commands.focus_upcoming_player_careers import (
            focus_upcoming_player_careers,
        )
        as_of = datetime(2026, 10, 30, 0, 15, tzinfo=utc.utc)
        kicked = as_of - timedelta(hours=60)
        base = Match.objects.get(home_team=self.home, away_team=self.away)
        old = Match.objects.create(
            home_team=self.home, away_team=self.away,
            tournament=base.tournament, season=base.season,
            start_timestamp=kicked,
        )
        ProviderMatchLink.objects.create(
            provider=self.api, match=old,
            external_match_id="9010",
            external_home_team_id="101",
            external_away_team_id="102",
            is_safe=True, is_verified=True,
        )
        report = focus_upcoming_player_careers(
            now=as_of, past_hours=48, hours=6,
            max_new_player_tasks=12, max_new_squads=0,
        )
        self.assertEqual(report["retrospective_matches"], 0)
        self.assertEqual(report["new_player_tasks_planned"], 0)
        self.assertEqual(report["db_writes"], 0)

    def test_focused_upcoming_horizon_and_promotion_cap_fail_closed(self):
        due = self.task(
            563, "/players/profiles", {"player": 563},
            "player", priority=50,
        )
        other_due = self.task(
            782, "/players/teams", {"player": 782},
            "player", priority=50,
        )
        with patch("requests.sessions.Session.request",
                   side_effect=AssertionError("HTTP forbidden")):
            out = StringIO()
            call_command(
                "focus_upcoming_player_careers", "--apply", "--hours", "6",
                stdout=out,
            )
            self.assertIn('"upcoming_matches": 0', out.getvalue())
            self.assertEqual(ProviderArchiveTask.objects.count(), 3)
            preview = StringIO()
            call_command(
                "focus_upcoming_player_careers",
                "--hours", "48", "--max-promotions", "1",
                stdout=preview,
            )
            self.assertIn('"over_promotion_cap": true', preview.getvalue())
            self.assertIn('"db_writes": 0', preview.getvalue())
            with self.assertRaisesMessage(Exception, "Promotion safety cap"):
                call_command(
                    "focus_upcoming_player_careers", "--apply",
                    "--hours", "48", "--max-promotions", "1",
                    stdout=StringIO(),
                )
        due.refresh_from_db()
        other_due.refresh_from_db()
        self.assertEqual(due.priority, 50)
        self.assertEqual(other_due.priority, 50)
        self.assertEqual(ProviderArchiveTask.objects.count(), 3)

    def test_focused_upcoming_respects_zero_new_squad_cap(self):
        with patch("requests.sessions.Session.request",
                   side_effect=AssertionError("HTTP forbidden")):
            out = StringIO()
            call_command(
                "focus_upcoming_player_careers", "--apply", "--hours", "48",
                "--max-new-squads", "0", stdout=out,
            )
        self.assertIn('"created": 0', out.getvalue())
        self.assertIn('"new_squad_tasks_deferred": 1', out.getvalue())
        self.assertFalse(ProviderArchiveTask.objects.filter(
            provider=self.api, endpoint="/players/squads",
            resource_id="102",
        ).exists())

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

    def test_active_player_injury_priority_requires_exact_owner_and_recent_season(self):
        year = timezone.now().year
        valid = self.task(
            563, "/injuries", {"player": 563, "season": year},
            "player", priority=48,
        )
        old = self.task(
            563, "/injuries", {"player": 563, "season": year - 3},
            "player", priority=48,
        )
        unscoped = self.task(
            563, "/injuries", {"player": 563},
            "player", priority=48,
        )
        foreign = self.task(
            999, "/injuries", {"player": 999, "season": year},
            "player", priority=48, resource=563,
        )
        with patch("requests.sessions.Session.request",
                   side_effect=AssertionError("No provider HTTP")):
            out = StringIO()
            call_command(
                "prioritize_active_player_careers", "--apply", stdout=out,
            )
            self.assertIn("promoted=1", out.getvalue())
        for item, priority in (
            (valid, 34), (old, 48), (unscoped, 48), (foreign, 48),
        ):
            item.refresh_from_db()
            self.assertEqual(item.priority, priority)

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
            self.assertIn("created=3", output.getvalue())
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

    def test_current_career_completeness_from_exact_saved_membership(self):
        # Offline recovery closes real Player Center gaps: saved native
        # membership confirms the two years, not guessed player age/team.
        from data_collector.api_football.paid_quota_policy import classify_task

        pid = 563
        current = timezone.now().year
        params = {"player": pid}
        task = self.task(
            pid, "/players/teams", params, "player", status="done",
        )
        receipt = ProviderArchiveReceipt.objects.create(
            provider=self.api, task=task,
            endpoint="/players/teams", params=params,
            http_status=200, payload_json_valid=True,
            observed_at=self.now,
        )
        ProviderArchiveEntityObservation.objects.create(
            provider=self.api, receipt=receipt,
            entity_type="player_team_history", external_id=str(pid),
            source_pointer="/response", observed_at=self.now,
            data={"player_id": pid, "teams": [
                {"team": {"id": 101, "name": "Home"},
                 "seasons": [current - 3, current - 1, current, current]},
            ]},
        )
        done = self.task(
            pid, "/players", {"id": pid, "season": current},
            "player_season", status="done", priority=48,
        )
        before = ProviderArchiveTask.objects.count()
        with patch("requests.sessions.Session.request",
                   side_effect=AssertionError("No football API HTTP")):
            out = StringIO()
            call_command(
                "restore_active_player_career_seasons",
                "--complete-current-career", stdout=out,
            )
            self.assertIn("DB_WRITES=0", out.getvalue())
            self.assertIn("verified_recent_seasons=2", out.getvalue())
            self.assertEqual(ProviderArchiveTask.objects.count(), before)

            out = StringIO()
            call_command(
                "restore_active_player_career_seasons",
                "--complete-current-career", "--apply", stdout=out,
            )
            self.assertIn("HTTP=0", out.getvalue())
            injury_tasks = list(ProviderArchiveTask.objects.filter(
                provider=self.api, endpoint="/injuries",
                resource_kind="player", resource_id=str(pid),
            ))
            self.assertEqual(
                {row.params["season"] for row in injury_tasks},
                {current - 1, current},
            )
            for row in injury_tasks:
                self.assertEqual(row.params["player"], pid)
                self.assertEqual(row.priority, 34)
                self.assertEqual(classify_task(row, year=current), "player")
            self.assertTrue(ProviderArchiveTask.objects.filter(
                provider=self.api, endpoint="/players",
                params={"id": pid, "season": current - 1},
                resource_kind="player_season", priority=31,
            ).exists())
            self.assertFalse(ProviderArchiveTask.objects.filter(
                provider=self.api, endpoint="/injuries",
                params={"player": pid, "season": current - 3},
            ).exists())
            done.refresh_from_db()
            self.assertEqual(done.status, "done")
            self.assertEqual(done.priority, 48)

            count_after = ProviderArchiveTask.objects.count()
            out = StringIO()
            call_command(
                "restore_active_player_career_seasons",
                "--complete-current-career", "--apply", stdout=out,
            )
            self.assertIn("created=0", out.getvalue())
            self.assertEqual(ProviderArchiveTask.objects.count(), count_after)

    def test_current_career_rejects_foreign_echo_in_saved_discovery(self):
        pid = 563
        params = {"player": pid}
        task = self.task(
            pid, "/players/seasons", params, "player", status="done",
        )
        receipt = ProviderArchiveReceipt.objects.create(
            provider=self.api, task=task, endpoint="/players/seasons",
            params=params, http_status=200, payload_json_valid=True,
            observed_at=self.now,
        )
        # A response with another player's source-native ID must never
        # schedule seasonal injury tasks for the originally queued person.
        body = json.dumps({
            "parameters": {"player": "999"},
            "response": [timezone.now().year],
        }).encode("utf-8")
        receipt.raw_body_gzip = gzip.compress(body)
        receipt.raw_body_size = len(body)
        receipt.save(update_fields=("raw_body_gzip", "raw_body_size"))
        with patch("requests.sessions.Session.request",
                   side_effect=AssertionError("No provider HTTP")):
            call_command(
                "restore_active_player_career_seasons",
                "--complete-current-career", "--apply",
                stdout=StringIO(),
            )
        self.assertFalse(ProviderArchiveTask.objects.filter(
            provider=self.api, endpoint="/injuries", params__player=pid,
        ).exists())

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


    def test_restore_saved_unprojected_gzip_receipt_and_promote_pending(self):
        # Old worktrees may have the immutable /players/teams response, but
        # never projected it as searchable player_team_history.
        pid = 563
        params = {"player": pid}
        task = ProviderArchiveTask.objects.create(
            provider=self.api, endpoint="/players/teams", params=params,
            resource_kind="player", resource_id=str(pid), status="done",
            request_hash=task_key("/players/teams", params),
        )
        payload = {
            "parameters": {"player": "563"}, "errors": [],
            "response": [{"team": {"id": 101, "name": "Home"},
                          "seasons": [2010, 2018, 2024, 2025]}],
        }
        body = json.dumps(payload).encode("utf-8")
        ProviderArchiveReceipt.objects.create(
            provider=self.api, task=task, endpoint="/players/teams",
            params=params, http_status=200, payload_json_valid=True,
            observed_at=self.now, raw_body_gzip=gzip.compress(body),
            raw_body_size=len(body), raw_sha256="b" * 64,
        )
        old = self.task(
            pid, "/players", {"id": pid, "season": 2018},
            "player_season", status="pending", priority=48,
        )
        member = self.task(
            782, "/players/teams", {"player": 782},
            "player", status="pending", priority=50,
        )
        before = ProviderArchiveTask.objects.count()
        with patch("requests.sessions.Session.request",
                   side_effect=AssertionError("No provider HTTP")):
            out = StringIO()
            call_command("restore_active_player_career_seasons", stdout=out)
            self.assertIn("saved_histories=1", out.getvalue())
            self.assertIn("verified_pre2025_seasons=3", out.getvalue())
            self.assertIn("priority_promotable=2", out.getvalue())
            self.assertEqual(ProviderArchiveTask.objects.count(), before)
            self.assertFalse(ProviderArchiveEntityObservation.objects.filter(
                entity_type="player_team_history").exists())

            out = StringIO()
            call_command("restore_active_player_career_seasons", "--apply",
                         stdout=out)
            self.assertIn("source_reprojected=1", out.getvalue())
            self.assertIn("promoted=2", out.getvalue())
            self.assertIn("created=3", out.getvalue())
            self.assertTrue(ProviderArchiveTask.objects.filter(
                endpoint="/players", params={"id": pid, "season": 2024},
                resource_kind="player_season", status="pending",
            ).exists())
            self.assertTrue(ProviderArchiveTask.objects.filter(
                endpoint="/players", params={"id": pid, "season": 2010},
                resource_kind="player_season", status="pending",
            ).exists())
            old.refresh_from_db()
            member.refresh_from_db()
            self.assertEqual(old.priority, 38)
            self.assertEqual(member.priority, 30)
            self.assertTrue(ProviderArchiveEntityObservation.objects.filter(
                entity_type="player_team_history", external_id="563",
                data__player_id=563,
            ).exists())
            out = StringIO()
            call_command("restore_active_player_career_seasons", "--apply",
                         stdout=out)
            self.assertIn("created=0", out.getvalue())
            self.assertIn("source_reprojected=0", out.getvalue())

    def test_restore_saved_receipt_rejects_wrong_echo(self):
        pid = 563
        params = {"player": pid}
        task = ProviderArchiveTask.objects.create(
            provider=self.api, endpoint="/players/teams", params=params,
            resource_kind="player", resource_id=str(pid), status="done",
            request_hash=task_key("/players/teams", params),
        )
        payload = {
            "parameters": {"player": "999"}, "errors": [],
            "response": [{"team": {"id": 101}, "seasons": [2011]}],
        }
        body = json.dumps(payload).encode("utf-8")
        ProviderArchiveReceipt.objects.create(
            provider=self.api, task=task, endpoint="/players/teams",
            params=params, http_status=200, payload_json_valid=True,
            raw_body_gzip=gzip.compress(body),
            raw_body_size=len(body), raw_sha256="c" * 64,
        )
        with patch("requests.sessions.Session.request",
                   side_effect=AssertionError("No provider HTTP")):
            call_command("restore_active_player_career_seasons",
                         "--apply", stdout=StringIO())
        self.assertFalse(ProviderArchiveTask.objects.filter(
            endpoint="/players", params={"id": pid, "season": 2011},
        ).exists())
        self.assertFalse(ProviderArchiveEntityObservation.objects.filter(
            entity_type="player_team_history",
        ).exists())
