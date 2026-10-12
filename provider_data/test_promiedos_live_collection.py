"""One offline gate for permission-gated independent LIVE collection and identity safety."""
import io
import json
import tempfile
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from football.models import Match, Season, Team, Tournament
from provider_data.management.commands.collect_promiedos import Command as BoardCollector
from provider_data.management.commands.collect_promiedos_live_safe import (
    HARD_DAILY_CAP, plan_live_poll,
)
from provider_data.models import Provider, ProviderFetchRun, ProviderMatchLink, ProviderRawSnapshot


class LivePollingPolicyTests(SimpleTestCase):
    def test_peak_demand_changes_frequency_without_quota_increase(self):
        now = timezone.now()
        self.assertEqual(plan_live_poll(
            now=now, active_count=40, used_today=0, last_poll=None,
        ), ("DUE", 6))
        self.assertEqual(plan_live_poll(
            now=now, active_count=10, used_today=0, last_poll=None,
        ), ("DUE", 10))
        self.assertEqual(plan_live_poll(
            now=now, active_count=2, used_today=0, last_poll=None,
        ), ("DUE", 20))
        self.assertEqual(plan_live_poll(
            now=now, active_count=40, used_today=0,
            last_poll=now - timedelta(minutes=2),
        ), ("COOLDOWN", 6))
        self.assertEqual(plan_live_poll(
            now=now, active_count=100, used_today=HARD_DAILY_CAP,
            last_poll=None,
        ), ("DAILY_CAP", 0))
        self.assertEqual(plan_live_poll(
            now=now, active_count=0, used_today=0, last_poll=None,
        ), ("NO_ACTIVE_FIXTURES", 0))

    def test_invalid_cap_rejected(self):
        with self.assertRaises(ValueError):
            plan_live_poll(
                now=timezone.now(), active_count=1, used_today=0,
                last_poll=None, cap=49,
            )


class LiveCollectionIntegrationTests(TestCase):
    def setUp(self):
        self.now = timezone.now().replace(second=0, microsecond=0)
        tournament = Tournament.objects.create(name="Independent live")
        season = Season.objects.create(name="2026", tournament=tournament)
        home = Team.objects.create(name="Alpha")
        away = Team.objects.create(name="Beta")
        self.match = Match.objects.create(
            tournament=tournament, season=season, home_team=home, away_team=away,
            start_timestamp=self.now - timedelta(minutes=10),
            status="live", home_score=0, away_score=0,
        )
        self.provider = Provider.objects.create(
            slug="promiedos", name="Promiedos", is_enabled=True,
        )
        self.link = ProviderMatchLink.objects.create(
            provider=self.provider, match=self.match, external_match_id="8899",
            source_kickoff=self.match.start_timestamp,
            is_safe=True, is_verified=True,
        )
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

    def _collect(self, args=("--collect",), env_enabled="1"):
        buffer = io.StringIO()
        with override_settings(BASE_DIR=Path(self.temp.name)):
            with patch.dict(
                "os.environ", {"MAGICSCORE_PROMIEDOS_LIVE_ENABLED": env_enabled},
            ):
                with patch(
                    "provider_data.management.commands.collect_promiedos_live_safe.call_command"
                ) as collector:
                    call_command("collect_promiedos_live_safe", *args, stdout=buffer)
                    return collector, buffer.getvalue()

    def test_manual_opt_in_only_and_nonexistent_provider(self):
        recorder, message = self._collect(args=())
        recorder.assert_not_called()
        self.assertIn("PREVIEW ONLY", message)
        recorder, message = self._collect(env_enabled="0")
        recorder.assert_not_called()
        self.assertIn("DISABLED", message)
        self.provider.is_enabled = False
        self.provider.save(update_fields=["is_enabled"])
        recorder, message = self._collect()
        recorder.assert_not_called()
        self.assertIn("provider disabled", message)

    def test_active_window_requests_one_bounded_append_poll(self):
        collector, message = self._collect()
        collector.assert_called_once()
        self.assertEqual(collector.call_args.args[0], "collect_promiedos")
        self.assertTrue(collector.call_args.kwargs["append_observations"])
        self.assertIn("POLL", message)

    def test_recent_run_enforces_cooldown_without_http(self):
        ProviderFetchRun.objects.create(
            provider=self.provider, capability="fixtures",
            scope_key="date:" + self.now.astimezone(
                __import__("zoneinfo").ZoneInfo("America/Argentina/Buenos_Aires")
            ).date().isoformat(),
            started_at=self.now,
            request_count=1,
        )
        collector, message = self._collect()
        collector.assert_not_called()
        self.assertIn("COOLDOWN", message)

    def test_daily_cap_counts_all_attempts_including_failures(self):
        for n in range(HARD_DAILY_CAP):
            ProviderFetchRun.objects.create(
                provider=self.provider,
                capability="fixtures",
                scope_key="date:historical",
                started_at=self.now,
                status="failed",
                request_count=1,
            )
        collector, message = self._collect()
        collector.assert_not_called()
        self.assertIn("DAILY_CAP", message)

    def test_no_active_matches_no_calls(self):
        self.match.status = "finished"
        self.match.save(update_fields=["status"])
        collector, message = self._collect()
        collector.assert_not_called()
        self.assertIn("no scheduled/LIVE", message)

    def test_append_only_real_collection_preserves_verified_identity(self):
        from provider_data.adapters.promiedos import PROMIEDOS_TZ
        source_start = self.match.start_timestamp.astimezone(PROMIEDOS_TZ)
        game = {
            "id": 8899,
            "start_time": source_start.strftime("%d-%m-%Y %H:%M"),
            "teams": [
                {"id": 11, "name": "Alpha"},
                {"id": 22, "name": "Beta"},
            ],
            "status": {"enum": 2},
            "scores": [1, 0],
        }
        response = {"leagues": [{
            "id": 12, "name": "Independent live",
            "games": [game],
        }]}
        payload = json.dumps(response).encode("utf-8")

        class FakeResponse:
            content = payload
            status_code = 200
            headers = {"content-type": "application/json"}

        with patch(
            "provider_data.management.commands.collect_promiedos.PromiedosClient"
        ) as client:
            client.return_value.get_games.return_value = FakeResponse()
            client.return_value.decode_json.return_value = response
            collector = BoardCollector()
            day = self.now.astimezone(PROMIEDOS_TZ).date()
            collector.collect(day, append_observations=True)
            collector.collect(day, append_observations=True)
            self.assertEqual(client.return_value.get_games.call_count, 2)

        self.assertEqual(
            ProviderRawSnapshot.objects.filter(
                provider=self.provider, request_key="games:" + day.isoformat(),
            ).count(), 2,
        )
        self.link.refresh_from_db()
        self.assertTrue(self.link.is_verified)
        self.assertEqual(self.link.match_id, self.match.pk)

    def test_known_verified_link_rejects_changed_native_team_identity(self):
        from provider_data.adapters.promiedos import PROMIEDOS_TZ
        self.link.external_home_team_id = "11"
        self.link.external_away_team_id = "22"
        self.link.save(update_fields=[
            "external_home_team_id", "external_away_team_id",
        ])
        game = {
            "id": 8899,
            "start_time": self.match.start_timestamp.astimezone(
                PROMIEDOS_TZ
            ).strftime("%d-%m-%Y %H:%M"),
            "teams": [
                {"id": 999, "name": "Wrong home"},
                {"id": 22, "name": "Beta"},
            ],
            "scores": [1, 0],
            "status": {"enum": 2},
        }
        result = BoardCollector().resolve_game(
            provider=self.provider,
            snapshot=None,
            league={"id": 1, "name": "Independent live"},
            game=game,
        )
        self.assertEqual(result, "KNOWN_LINK_CONFLICT")
        self.link.refresh_from_db()
        self.assertTrue(self.link.is_verified)
        self.assertEqual(self.link.external_home_team_id, "11")

    def test_conflicting_native_id_never_reassigned(self):
        league = self.match.tournament
        season = self.match.season
        second = Match.objects.create(
            tournament=league, season=season,
            home_team=self.match.home_team,
            away_team=self.match.away_team,
            status="live", start_timestamp=self.now,
        )
        game = {
            "id": "8899", "teams": [{}, {}], "scores": [0, 0],
        }
        with self.assertRaises(CommandError):
            BoardCollector().accept_match(
                provider=self.provider,
                snapshot=None,
                match=second,
                game=game,
                league={},
                kickoff=self.now,
                direct=1.0, reverse=0.0, margin=1.0,
                method="provider_id", confidence=1.0,
            )
        self.link.refresh_from_db()
        self.assertEqual(self.link.match_id, self.match.pk)
        self.assertTrue(self.link.is_verified)
