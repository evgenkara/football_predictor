"""Bounded stale BSD queue parking and recent native player priority tests."""
import os
from datetime import timedelta
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from provider_data.archive_models import (
    ProviderArchiveEntityObservation, ProviderArchiveReceipt,
    ProviderArchiveTask,
)
from provider_data.archive_plan import expand, task_key, _bsd_event_date
from provider_data.models import Provider


class SourceDateAndPlayerPriorityTests(SimpleTestCase):
    def test_bsd_event_date_is_a_valid_source_date(self):
        self.assertEqual(
            _bsd_event_date({"id": 11, "event_date": "2026-10-20T19:00:00+00:00"}),
            timezone.datetime(2026, 10, 20).date(),
        )

    def test_old_and_undated_bsd_events_do_not_spawn_tasks(self):
        bsd = SimpleNamespace(slug="bsd_football")
        task = SimpleNamespace(
            endpoint="/events/", source_since=timezone.datetime(2026, 10, 1).date(),
            params={}, resource_kind="date",
        )
        today = timezone.now().date()
        payload = {"results": [
            {"id": 10, "event_date": (today - timedelta(days=9)).isoformat()},
            {"id": 11},  # unknown date -> fail closed
            {"id": 12, "event_date": (today + timedelta(days=1)).isoformat()},
        ]}
        with patch.dict(os.environ, {"MAGICSCORE_BSD_AVAILABILITY_FIRST": "1"}), patch(
            "provider_data.archive_plan._utc_today", return_value=today
        ), patch("provider_data.archive_openapi.discover_entity_gets") as discover, patch(
            "provider_data.archive_plan.enqueue", return_value=1
        ) as enqueue:
            count = expand(bsd, task, payload)
        self.assertEqual(count, 2)
        self.assertEqual([c.args[1] for c in enqueue.call_args_list], [
            "/events/12/", "/events/12/availability/",
        ])
        discover.assert_not_called()

    def test_valid_fixture_lineup_prioritizes_only_with_explicit_flag(self):
        api = SimpleNamespace(slug="api_football")
        task = SimpleNamespace(
            endpoint="/fixtures/lineups", resource_kind="fixture",
            params={"fixture": 555}, source_since=timezone.now().date(),
        )
        payload = {"response": [{
            "startXI": [{"player": {"id": 7654}}],
            "substitutes": [],
        }]}
        with patch.dict(os.environ, {"MAGICSCORE_ACTIVE_PLAYER_PRIORITY": "1", "MAGICSCORE_ARCHIVE_CURRENT_ONLY": "1"}), patch(
            "provider_data.archive_plan.enqueue", return_value=1
        ) as enqueue:
            self.assertEqual(expand(api, task, payload), 6)
        self.assertTrue(all(c.kwargs["priority"] == 14
                            for c in enqueue.call_args_list))
        with patch.dict(os.environ, {"MAGICSCORE_ACTIVE_PLAYER_PRIORITY": "0"}), patch(
            "provider_data.archive_plan.enqueue", return_value=1
        ) as enqueue:
            self.assertEqual(expand(api, task, payload), 6)
        self.assertTrue(all(c.kwargs["priority"] == 50
                            for c in enqueue.call_args_list))

    def test_season_priority_requires_proven_lineage(self):
        api = SimpleNamespace(slug="api_football")
        payload = {"response": [2024, 2025, 2026],
                   "parameters": {"player": "7654"}}
        task = SimpleNamespace(
            endpoint="/players/seasons", resource_kind="player",
            params={"player": 7654}, source_since=timezone.now().date(),
            priority=14,
        )
        with patch.dict(os.environ, {"MAGICSCORE_ACTIVE_PLAYER_PRIORITY": "1"}), patch(
            "provider_data.archive_plan.enqueue", return_value=1
        ) as enqueue:
            self.assertEqual(expand(api, task, payload), 3)
        self.assertTrue(all(c.kwargs["priority"] == 18
                            for c in enqueue.call_args_list))

    def test_lineup_without_exact_fixture_owner_cannot_raise_priority(self):
        api = SimpleNamespace(slug="api_football")
        task = SimpleNamespace(
            endpoint="/fixtures/lineups", resource_kind="index",
            params={}, source_since=timezone.now().date(),
        )
        payload = {"response": [{"startXI": [{"player": {"id": 11}}]}]}
        with patch.dict(os.environ, {"MAGICSCORE_ACTIVE_PLAYER_PRIORITY": "1", "MAGICSCORE_ARCHIVE_CURRENT_ONLY": "1"}), patch(
            "provider_data.archive_plan.enqueue", return_value=1
        ) as enqueue:
            expand(api, task, payload)
        self.assertTrue(all(c.kwargs["priority"] == 50
                            for c in enqueue.call_args_list))


class BSDStaleParkingTests(TestCase):
    def setUp(self):
        self.bsd = Provider.objects.create(slug="bsd_football", name="BSD")
        self.now = timezone.now()

    def observed(self, match_id, kickoff):
        params = {"date_from": "2026-10-01"}
        task, _ = ProviderArchiveTask.objects.get_or_create(
            provider=self.bsd, request_hash=task_key("/events/", params),
            defaults={"endpoint": "/events/", "params": params,
                      "resource_kind": "date"},
        )
        receipt = ProviderArchiveReceipt.objects.create(
            provider=self.bsd, task=task, endpoint="/events/",
            params=params, http_status=200, payload_json_valid=True,
            raw_sha256="a" * 64, observed_at=self.now,
        )
        value = {"id": int(match_id)}
        if kickoff is not None:
            value["event_date"] = kickoff.isoformat()
        return ProviderArchiveEntityObservation.objects.create(
            provider=self.bsd, receipt=receipt, entity_type="match",
            external_id=str(match_id), source_pointer="/results/0",
            observed_at=self.now, data=value,
        )

    def event_task(self, match_id, path="stats", status="pending"):
        endpoint = f"/events/{match_id}/{path}/"
        return ProviderArchiveTask.objects.create(
            provider=self.bsd, request_hash=task_key(endpoint, {}),
            endpoint=endpoint, resource_kind="event",
            resource_id=str(match_id), status=status, priority=50,
        )

    def run_park(self, *args):
        output = StringIO()
        call_command("park_bsd_stale_event_tasks", *args, stdout=output)
        return output.getvalue()

    def test_dry_run_apply_and_restore_preserve_raw(self):
        old = self.observed("101", (self.now - timedelta(days=12)).date())
        self.observed("102", self.now.date())
        self.observed("103", None)
        target = self.event_task("101")
        current = self.event_task("102")
        unknown = self.event_task("103")
        running = self.event_task("101", "lineups", status="running")
        with patch("requests.sessions.Session.request",
                   side_effect=AssertionError("Provider HTTP forbidden")):
            out = self.run_park()
            self.assertIn("eligible_tasks=1 parked=0", out)
            target.refresh_from_db()
            self.assertEqual(target.status, "pending")
            out = self.run_park("--apply")
            self.assertIn("eligible_tasks=1 parked=1", out)
            out = self.run_park("--restore", "--apply")
            self.assertIn("restored=1", out)
        for obj in (target, current, unknown, running):
            obj.refresh_from_db()
        self.assertEqual(target.status, "pending")
        self.assertEqual(current.status, "pending")
        self.assertEqual(unknown.status, "pending")
        self.assertEqual(running.status, "running")
        self.assertTrue(ProviderArchiveEntityObservation.objects.filter(pk=old.pk).exists())

    def test_newer_rescheduled_source_date_protects_old_task(self):
        self.observed("202", (self.now - timedelta(days=25)).date())
        self.observed("202", (self.now + timedelta(days=2)).date())
        target = self.event_task("202")
        out = self.run_park("--apply")
        self.assertIn("parked=0", out)
        target.refresh_from_db()
        self.assertEqual(target.status, "pending")

    def test_verified_current_canonical_link_blocks_parking(self):
        from football.models import Match, Season, Team, Tournament
        from provider_data.models import ProviderMatchLink

        self.observed("211", (self.now - timedelta(days=12)).date())
        target = self.event_task("211")
        home = Team.objects.create(name="BSD Home")
        away = Team.objects.create(name="BSD Away")
        league = Tournament.objects.create(name="BSD League")
        season = Season.objects.create(name="2026", tournament=league)
        match = Match.objects.create(
            home_team=home, away_team=away,
            tournament=league, season=season,
            start_timestamp=self.now + timedelta(days=1),
        )
        ProviderMatchLink.objects.create(
            provider=self.bsd, match=match, external_match_id="211",
            is_verified=True, is_safe=True,
        )
        output = self.run_park("--apply")
        self.assertIn("parked=0", output)
        target.refresh_from_db()
        self.assertEqual(target.status, "pending")

    def test_cap_fails_without_partial_writes(self):
        self.observed("301", (self.now - timedelta(days=10)).date())
        for name in ("stats", "incidents"):
            self.event_task("301", name)
        with self.assertRaises(CommandError):
            self.run_park("--apply", "--max-tasks", "1")
        self.assertEqual(ProviderArchiveTask.objects.filter(
            provider=self.bsd, resource_kind="event", status="pending",
        ).count(), 2)

    def test_active_player_reprioritization_updates_existing_native_task(self):
        from provider_data.archive_plan import enqueue
        api = Provider.objects.create(slug="api_football", name="API-Football")
        params = {"player": 7654}
        task = ProviderArchiveTask.objects.create(
            provider=api, endpoint="/players/seasons",
            params=params, resource_kind="player", resource_id="7654",
            status="pending", priority=50,
            request_hash=task_key("/players/seasons", params),
        )
        with patch.dict(os.environ, {"MAGICSCORE_ACTIVE_PLAYER_PRIORITY": "1"}):
            self.assertEqual(enqueue(
                api, "/players/seasons", params, priority=14,
                kind="player", resource_id="7654",
            ), 0)
        task.refresh_from_db()
        self.assertEqual(task.priority, 14)
        self.assertEqual(ProviderArchiveTask.objects.filter(provider=api).count(), 1)

    def test_only_native_event_kind_is_parked(self):
        self.observed("401", (self.now - timedelta(days=7)).date())
        event = self.event_task("401", "stats")
        live = self.event_task("401", "incidents")
        live.resource_kind = "live_detail"
        live.save(update_fields=["resource_kind"])
        self.run_park("--apply")
        event.refresh_from_db()
        live.refresh_from_db()
        self.assertEqual(event.status, "skipped")
        self.assertEqual(live.status, "pending")
