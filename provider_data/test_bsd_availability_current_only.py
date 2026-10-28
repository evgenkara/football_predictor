"""No DB/provider HTTP: BSD match availability-first and CURRENT_ONLY safety."""
import os
from datetime import date, datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase

from provider_data.archive_plan import expand


class BSDAvailabilityCurrentOnlyTests(SimpleTestCase):
    provider = SimpleNamespace(slug="bsd_football")
    source_since = date(2026, 10, 1)

    def task(self, endpoint, kind="event"):
        return SimpleNamespace(
            endpoint=endpoint, params={},
            source_since=self.source_since, resource_kind=kind,
        )

    def test_list_adds_only_detail_and_availability_as_current_only_events(self):
        payload = {"results": [{
            "id": 223510,
            "event_date": datetime.now(timezone.utc).isoformat(),
        }]}
        with patch.dict(os.environ, {"MAGICSCORE_BSD_AVAILABILITY_FIRST": "1"}), (
            patch("provider_data.archive_openapi.discover_entity_gets")
        ) as discover, patch("provider_data.archive_plan.enqueue",
                             return_value=1) as enqueue:
            added = expand(self.provider, self.task("/events/"), payload)
        self.assertEqual(added, 2)
        self.assertEqual([call.args[1] for call in enqueue.call_args_list], [
            "/events/223510/", "/events/223510/availability/",
        ])
        # archive_runner._acquire(CURRENT_ONLY=1) filters unmatched/old
        # resource_kind=event, not a novel event_availability bypass.
        self.assertTrue(all(
            call.kwargs["kind"] == "event"
            for call in enqueue.call_args_list
        ))
        discover.assert_not_called()

    def test_positive_available_fields_only(self):
        payload = {"event_id": 223510, "status": "finished", "available": {
            "stats": True, "lineups": False, "incidents": True,
            "player_stats": True, "prediction": False, "odds": False,
            "broadcasts": False,
        }}
        with patch.dict(os.environ, {"MAGICSCORE_BSD_AVAILABILITY_FIRST": "1"}), (
            patch("provider_data.archive_plan.enqueue", return_value=1)
        ) as enqueue:
            added = expand(self.provider,
                           self.task("/events/223510/availability/"), payload)
        self.assertEqual(added, 3)
        self.assertEqual([call.args[1] for call in enqueue.call_args_list], [
            "/events/223510/stats/", "/events/223510/incidents/",
            "/events/223510/player-stats/",
        ])
        self.assertTrue(all(
            call.kwargs["kind"] == "event"
            for call in enqueue.call_args_list
        ))

    def test_missing_or_nonpositive_availability_never_fans_out(self):
        for available in (None, {}, {"stats": False}, {"stats": "true"}):
            with self.subTest(available=available), patch.dict(
                os.environ, {"MAGICSCORE_BSD_AVAILABILITY_FIRST": "1"}
            ), patch("provider_data.archive_plan.enqueue",
                     return_value=1) as enqueue:
                self.assertEqual(expand(
                    self.provider, self.task("/events/223510/availability/"),
                    {"available": available},
                ), 0)
                enqueue.assert_not_called()

    def test_default_preserves_full_expansion(self):
        with patch.dict(os.environ, {"MAGICSCORE_BSD_AVAILABILITY_FIRST": "0"}), (
            patch("provider_data.archive_openapi.discover_entity_gets")
        ), patch("provider_data.archive_plan.enqueue",
                 return_value=1) as enqueue:
            added = expand(self.provider, self.task("/events/"), {
                "results": [{"id": 223510,
                             "event_date": "2026-10-25T18:00:00+00:00"}],
            })
        self.assertGreater(added, 10)
        self.assertIn("/events/223510/social/",
                      [c.args[1] for c in enqueue.call_args_list])

    def test_opt_in_live_detail_uses_availability_gate(self):
        with patch.dict(os.environ, {
            "MAGICSCORE_BSD_AVAILABILITY_FIRST": "1",
            "MAGICSCORE_ARCHIVE_LIVE_DETAILS": "1",
        }), patch("provider_data.archive_plan.expire_live_details"), (
            patch("provider_data.archive_plan.enqueue", return_value=1)
        ) as enqueue:
            added = expand(self.provider, self.task("/events/live/"), {
                "results": [{"id": 223510}],
            })
        self.assertEqual(added, 3)
        self.assertEqual([c.args[1] for c in enqueue.call_args_list], [
            "/events/223510/", "/events/223510/availability/",
            "/events/223510/incidents/",
        ])
        self.assertTrue(all(c.kwargs["kind"] == "live_detail"
                            for c in enqueue.call_args_list))

    def test_live_available_promotes_true_stats_only(self):
        with patch.dict(os.environ, {
            "MAGICSCORE_BSD_AVAILABILITY_FIRST": "1",
            "MAGICSCORE_ARCHIVE_LIVE_DETAILS": "1",
        }), patch("provider_data.archive_plan.enqueue",
                 return_value=1) as enqueue:
            added = expand(
                self.provider, self.task("/events/223510/availability/"),
                {"status": "live",
                 "available": {"stats": True, "lineups": False,
                               "incidents": True, "player_stats": False}},
            )
        self.assertEqual(added, 2)
        self.assertTrue(all(c.kwargs["kind"] == "live_detail"
                            for c in enqueue.call_args_list))
