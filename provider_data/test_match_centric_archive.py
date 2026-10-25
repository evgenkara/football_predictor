"""Availability-first BSD match capture and protected minute LIVE tests.

No HTTP, DB writes or provider credentials are required.
"""
from datetime import date
import os
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase

from provider_data.archive_plan import _refresh_seconds, expand


class AvailabilityFirstArchiveTests(SimpleTestCase):
    provider = SimpleNamespace(slug="bsd_football")
    since = date(2026, 10, 1)

    def task(self, endpoint, params=None):
        return SimpleNamespace(
            endpoint=endpoint, params=params or {},
            source_since=self.since, resource_kind="event",
        )

    def test_bsd_event_discovery_adds_only_detail_and_availability(self):
        payload = {"results": [{
            "id": 223510, "event_date": "2026-10-25T18:00:00+00:00",
            "status": "finished",
        }]}
        with patch.dict(os.environ, {"MAGICSCORE_BSD_AVAILABILITY_FIRST": "1"}), (
            patch("provider_data.archive_openapi.discover_entity_gets")
        ) as discover, patch("provider_data.archive_plan.enqueue", return_value=1) as enqueue:
            added = expand(self.provider, self.task("/events/"), payload)
        endpoints = [call.args[1] for call in enqueue.call_args_list]
        self.assertEqual(added, 2)
        self.assertEqual(endpoints, [
            "/events/223510/",
            "/events/223510/availability/",
        ])
        self.assertNotIn("/events/223510/social/", endpoints)
        discover.assert_not_called()

    def test_only_available_bsd_fields_are_queued(self):
        response = {
            "event_id": 223510, "status": "finished",
            "available": {
                "stats": True, "lineups": False,
                "incidents": True, "player_stats": True,
                "prediction": False, "odds": False,
                "broadcasts": False,
            },
        }
        with patch.dict(os.environ, {"MAGICSCORE_BSD_AVAILABILITY_FIRST": "1"}), (
            patch("provider_data.archive_plan.enqueue", return_value=1)
        ) as enqueue:
            added = expand(
                self.provider,
                self.task("/events/223510/availability/"),
                response,
            )
        endpoints = [call.args[1] for call in enqueue.call_args_list]
        self.assertEqual(added, 3)
        self.assertEqual(endpoints, [
            "/events/223510/stats/",
            "/events/223510/incidents/",
            "/events/223510/player-stats/",
        ])

    def test_missing_availability_cannot_fan_out(self):
        with patch.dict(os.environ, {"MAGICSCORE_BSD_AVAILABILITY_FIRST": "1"}), (
            patch("provider_data.archive_plan.enqueue", return_value=1)
        ) as enqueue:
            added = expand(
                self.provider,
                self.task("/events/223510/availability/"),
                {"available": None},
            )
        self.assertEqual(added, 0)
        enqueue.assert_not_called()

    def test_default_mode_does_not_change_existing_capture(self):
        with patch.dict(os.environ, {
            "MAGICSCORE_BSD_AVAILABILITY_FIRST": "0",
        }), patch(
            "provider_data.archive_openapi.discover_entity_gets"
        ), patch("provider_data.archive_plan.enqueue", return_value=1) as enqueue:
            added = expand(
                self.provider,
                self.task("/events/"),
                {"results": [{
                    "id": 223510, "event_date": "2026-10-25T18:00:00+00:00",
                }]},
            )
        endpoints = [call.args[1] for call in enqueue.call_args_list]
        self.assertGreater(added, 10)
        self.assertIn("/events/223510/player-stats/", endpoints)

    def test_minute_live_is_api_only_and_opt_in(self):
        api = SimpleNamespace(slug="api_football")
        params = {"live": "all"}
        with patch.dict(os.environ, {
            "MAGICSCORE_ARCHIVE_MINUTE_LIVE": "1",
        }):
            self.assertEqual(_refresh_seconds(api, "/fixtures", params), 60)
            self.assertNotEqual(
                _refresh_seconds(self.provider, "/events/live/", {}), 60
            )
        with patch.dict(os.environ, {
            "MAGICSCORE_ARCHIVE_MINUTE_LIVE": "0",
            "MAGICSCORE_ARCHIVE_LIVE_DETAILS": "0",
        }):
            self.assertEqual(_refresh_seconds(api, "/fixtures", params), 600)

    def test_confirmed_api_fixture_players_receive_high_priority(self):
        api = SimpleNamespace(slug="api_football")
        payload = {"response": [{
            "team": {"id": 10},
            "startXI": [{"player": {"id": 7654, "name": "Test"}}],
            "substitutes": [],
        }]}
        task = SimpleNamespace(
            endpoint="/fixtures/lineups", params={"fixture": 555},
            source_since=self.since, resource_kind="fixture",
        )
        with patch.dict(os.environ, {"MAGICSCORE_ACTIVE_PLAYER_PRIORITY": "1"}), (
            patch("provider_data.archive_plan.enqueue", return_value=1)
        ) as enqueue:
            added = expand(api, task, payload)
        self.assertEqual(added, 6)
        self.assertTrue(all(
            call.kwargs["priority"] == 14
            for call in enqueue.call_args_list
        ))

    def test_recent_fixture_derived_career_seasons_get_priority(self):
        api = SimpleNamespace(slug="api_football")
        task = SimpleNamespace(
            endpoint="/players/seasons", params={"player": 7654},
            priority=14, source_since=self.since, resource_kind="player",
        )
        with patch.dict(os.environ, {"MAGICSCORE_ACTIVE_PLAYER_PRIORITY": "1"}), (
            patch("provider_data.archive_plan.enqueue", return_value=1)
        ) as enqueue:
            added = expand(api, task, {
                "parameters": {"player": "7654"},
                "response": [2025, 2026],
            })
        self.assertEqual(added, 2)
        self.assertTrue(all(
            call.args[1] == "/players"
            and call.kwargs["priority"] == 18
            for call in enqueue.call_args_list
        ))

    def test_player_priority_is_disabled_by_default(self):
        api = SimpleNamespace(slug="api_football")
        task = SimpleNamespace(
            endpoint="/fixtures/lineups", params={"fixture": 555},
            source_since=self.since, resource_kind="fixture",
        )
        with patch.dict(os.environ, {"MAGICSCORE_ACTIVE_PLAYER_PRIORITY": "0"}), (
            patch("provider_data.archive_plan.enqueue", return_value=1)
        ) as enqueue:
            expand(api, task, {
                "response": [{"startXI": [{"player": {"id": 7654}}],
                              "substitutes": []}],
            })
        self.assertTrue(all(
            call.kwargs["priority"] == 50
            for call in enqueue.call_args_list
        ))
