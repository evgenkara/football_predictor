"""Full archive checks: bytes, dates, pagination, expansion, provider 429.

Never connect to a real provider or consume any subscription quota.
"""
import gzip
import json
from datetime import date, timedelta
from unittest.mock import patch
from tempfile import TemporaryDirectory
import os

import requests
from django.test import TestCase, SimpleTestCase
from django.utils import timezone

from provider_data.archive_models import ProviderArchiveTask, ProviderArchiveReceipt
from provider_data.archive_plan import START_DATE, enqueue, expand, seed, task_key
from provider_data.archive_runner import run
from provider_data.models import Provider


def fake_http(status, body, headers=None):
    response = requests.Response()
    response.status_code = status
    response._content = body
    response.headers.update(headers or {"Content-Type": "application/json"})
    return response


class BSDArchivePacingTests(SimpleTestCase):
    def test_shared_slot_spacing_and_monotonic_reboot(self):
        """Repeated processes reserve starts at least 0.51s apart."""
        from pathlib import Path
        from provider_data.archive_pacing import (
            INTERVAL_SECONDS, wait_bsd_archive_slot,
        )

        clock = {"now": 500.0}
        sleeps = []

        def sleep(seconds):
            sleeps.append(seconds)
            clock["now"] += seconds

        with TemporaryDirectory() as directory:
            path = Path(directory) / "bsd-pacer.state"
            with patch.dict(os.environ, {
                "MAGICSCORE_BSD_ARCHIVE_PACER_FILE": str(path),
            }), patch("provider_data.archive_pacing.time.monotonic",
                       side_effect=lambda: clock["now"]), patch(
                    "provider_data.archive_pacing.time.sleep",
                    side_effect=sleep):
                wait_bsd_archive_slot()
                self.assertEqual(float(path.read_text()), 500.0)
                wait_bsd_archive_slot()
                self.assertGreaterEqual(clock["now"] - 500.0,
                                        INTERVAL_SECONDS - 1e-8)
                self.assertEqual(len(sleeps), 1)

                # No sleep after the monotonic clock resets across reboot.
                clock["now"] = 2.0
                wait_bsd_archive_slot()
                self.assertEqual(float(path.read_text()), 2.0)
                self.assertEqual(len(sleeps), 1)


class CompleteArchiveTests(TestCase):
    def setUp(self):
        self.api = Provider.objects.create(
            slug="api_football", name="API-Football",
        )
        self.bsd = Provider.objects.create(
            slug="bsd_football", name="BSD",
        )

    def test_actual_daily_headers_and_utc_live_allowance(self):
        from provider_data.archive_budget import (
            LIVE_DAILY_MAX, parse_upstream_headers, utc_midnight_tomorrow,
        )
        from datetime import datetime, timezone as UTC
        self.assertEqual(LIVE_DAILY_MAX, 500)
        self.assertEqual(
            parse_upstream_headers("api_football", {
                "X-RateLimit-Requests-Limit": "7500",
                "X-RateLimit-Requests-Remaining": "3176",
                "X-RateLimit-Remaining": "44",
            }),
            (7500, 3176),  # NOT the per-minute 44
        )
        self.assertEqual(
            parse_upstream_headers("bsd_football", {
                "RateLimit": '"football";r=7450;t=3600',
            }), (None, 7450),
        )
        self.assertEqual(
            utc_midnight_tomorrow(
                datetime(2026, 10, 14, 23, 50, tzinfo=UTC.utc),
            ).isoformat(), "2026-10-15T00:00:00+00:00",
        )

    def test_calendar_is_future_first_then_today_then_recent_history(self):
        from provider_data.archive_plan import (
            _utc_today, seed_future_calendar, reprioritize_date_backlog,
        )
        from django.utils import timezone as tz
        today = _utc_today()
        beginning = today - timedelta(days=3)
        seed(self.api, start=beginning, end=today)
        with patch.dict("os.environ", {
            "MAGICSCORE_ARCHIVE_FUTURE_DAYS": "14",
        }):
            created = seed_future_calendar(self.api, today=today)
            self.assertEqual(created, 14)
            self.assertEqual(seed_future_calendar(self.api, today=today), 0)
        # Oldest date tasks may already have been enqueued by an old collector.
        ProviderArchiveTask.objects.filter(
            provider=self.api, resource_kind="date",
            params__date=beginning.isoformat(),
        ).update(priority=20)
        reprioritize_date_backlog(self.api, today=today)
        day_priority = {
            obj.resource_id: obj.priority for obj in
            ProviderArchiveTask.objects.filter(
                provider=self.api, resource_kind="date",
            )
        }
        self.assertEqual(day_priority[str(today + timedelta(days=1))], 5)
        self.assertEqual(day_priority[str(today)], 6)
        self.assertEqual(day_priority[str(today - timedelta(days=1))], 21)
        self.assertEqual(day_priority[str(beginning)], 23)

    def test_backward_history_seeds_without_overwriting_october_or_reseeding(self):
        from provider_data.archive_plan import (
            seed_older_history, _utc_today,
        )
        seed(self.api, start=START_DATE, end=_utc_today())
        with patch.dict("os.environ", {
            "MAGICSCORE_ARCHIVE_HISTORY_EARLIEST": "2026-09-01",
        }):
            self.assertEqual(seed_older_history(self.api), 7)
            self.assertEqual(seed_older_history(self.api), 7)
        day = ProviderArchiveTask.objects.get(
            provider=self.api, endpoint="/fixtures",
            params={"date": "2026-09-30"},
        )
        self.assertEqual(day.source_since, date(2026, 9, 30))
        self.assertEqual(day.resource_kind, "date")
        self.assertTrue(ProviderArchiveTask.objects.filter(
            provider=self.api, params={"date": "2026-10-01"},
        ).exists())

    def test_player_teams_and_trophies_archive_as_one_verified_native_player(self):
        from provider_data.archive_projection import project_archive_entities
        from provider_data.archive_models import ProviderArchiveEntityObservation

        enqueue(self.api, "/players", {"team": 501, "season": 2026, "page": 1})
        player_task = ProviderArchiveTask.objects.get(
            provider=self.api, endpoint="/players",
        )
        expand(self.api, player_task, {
            "response": [{"player": {"id": 701, "name": "Verified Winger"},
                          "statistics": []}],
        })
        self.assertTrue(ProviderArchiveTask.objects.filter(
            provider=self.api, endpoint="/players/teams",
            params={"player": 701},
        ).exists())

        tasks = []
        for endpoint in ("/players/teams", "/trophies"):
            task = ProviderArchiveTask.objects.get(
                provider=self.api, endpoint=endpoint,
                params={"player": 701},
            )
            tasks.append(task)
        membership = {
            "get": "players/teams", "parameters": {"player": "701"},
            "response": [
                {"team": {"id": 501, "name": "Verified Club"},
                 "seasons": [2024, 2025, 2026]},
                {"team": {"id": 777, "name": "Previous Club"},
                 "seasons": [2022, 2023]},
            ],
        }
        trophies = {
            "get": "trophies", "parameters": {"player": "701"},
            "response": [
                {"league": "National Cup", "country": "Ukraine",
                 "season": "2025", "place": "Winner"},
                {"league": "Domestic League", "country": "Ukraine",
                 "season": "2026", "place": "Runner-up"},
            ],
        }
        for task, payload in zip(tasks, (membership, trophies)):
            receipt = ProviderArchiveReceipt.objects.create(
                provider=self.api, task=task,
                endpoint=task.endpoint, params=task.params,
                http_status=200, raw_sha256="a" * 64,
            )
            self.assertEqual(project_archive_entities(receipt, payload), 1)

        rows = list(ProviderArchiveEntityObservation.objects.filter(
            provider=self.api, external_id="701",
        ).order_by("entity_type"))
        self.assertEqual(
            [x.entity_type for x in rows],
            ["player_team_history", "player_trophies"],
        )
        self.assertEqual(len(rows[0].data["teams"]), 2)
        self.assertEqual(rows[0].data["player_id"], 701)
        self.assertEqual(len(rows[1].data["trophies"]), 2)

        # Every provider-confirmed season is queued exactly once, not
        # invented from memberships or double-counted across clubs.
        rich_membership = {
            **membership,
            "response": [
                {"team": {"id": 501, "name": "Verified Club"},
                 "seasons": [2016, 2017, 2018, 2019, 2020, 2021, 2022, 2023, 2024, 2025, 2026]},
                {"team": {"id": 777, "name": "Previous Club"},
                 "seasons": [2023, 2024, 2025]},
            ],
        }
        expand(self.api, tasks[0], rich_membership)
        seasons = list(ProviderArchiveTask.objects.filter(
            provider=self.api, endpoint="/players", params__id=701,
        ).values_list("params", flat=True))
        self.assertEqual(
            {item["season"] for item in seasons},
            set(range(2016, 2027)),
        )
        self.assertEqual(len(seasons), 11)
        expand(self.api, tasks[0], rich_membership)
        self.assertEqual(ProviderArchiveTask.objects.filter(
            provider=self.api, endpoint="/players", params__id=701,
        ).count(), 11)

        # Echoed provider parameters must match the request's player owner.
        foreign = {
            **membership, "parameters": {"player": "999"},
        }
        receipt = ProviderArchiveReceipt.objects.create(
            provider=self.api, task=tasks[0],
            endpoint="/players/teams", params={"player": 701},
            http_status=200, raw_sha256="b" * 64,
        )
        self.assertEqual(project_archive_entities(receipt, foreign), 0)

    def test_verified_native_seasons_queue_only_bounded_player_injuries(self):
        # Saved career years are the only authority. API-Football requires
        # player + season for injury history, unlike /sidelined.
        from provider_data.archive_plan import _utc_today
        from data_collector.api_football.paid_quota_policy import classify_task

        current = _utc_today().year
        native_id = 701
        enqueue(self.api, "/players/teams", {"player": native_id},
                kind="player", resource_id=str(native_id))
        task = ProviderArchiveTask.objects.get(
            provider=self.api, endpoint="/players/teams",
        )
        payload = {
            "parameters": {"player": str(native_id)},
            "response": [
                {"team": {"id": 501, "name": "Verified Club",
                          "national": False},
                 "seasons": [current - 3, current - 1, current, current]},
            ],
        }
        expand(self.api, task, payload)
        injuries = ProviderArchiveTask.objects.filter(
            provider=self.api, endpoint="/injuries",
            resource_kind="player", resource_id=str(native_id),
        )
        self.assertEqual(
            {item.params["season"] for item in injuries},
            {current - 1, current},
        )
        for item in injuries:
            self.assertEqual(item.params["player"], native_id)
            self.assertEqual(classify_task(item, year=current), "player")

        expand(self.api, task, payload)
        self.assertEqual(injuries.count(), 2)
        self.assertEqual(
            ProviderArchiveTask.objects.filter(
                provider=self.api, endpoint="/players",
                resource_kind="player_season", resource_id=str(native_id),
            ).count(), 3,
        )

        # Foreign source echoes must not populate either statistics or
        # injury queue, even if the response contains plausible years.
        enqueue(self.api, "/players/seasons", {"player": 999},
                kind="player", resource_id="999")
        foreign_task = ProviderArchiveTask.objects.get(
            provider=self.api, endpoint="/players/seasons",
        )
        expand(self.api, foreign_task, {
            "parameters": {"player": str(native_id)},
            "response": [current],
        })
        self.assertFalse(ProviderArchiveTask.objects.filter(
            provider=self.api, endpoint="/injuries",
            params={"player": 999, "season": current},
        ).exists())

    def test_player_trophies_from_coach_request_not_assigned_to_player(self):
        from provider_data.archive_projection import project_archive_entities

        enqueue(self.api, "/trophies", {"coach": 888})
        task = ProviderArchiveTask.objects.get(
            provider=self.api, endpoint="/trophies", params={"coach": 888},
        )
        receipt = ProviderArchiveReceipt.objects.create(
            provider=self.api, task=task, endpoint="/trophies",
            params={"coach": 888}, http_status=200, raw_sha256="c" * 64,
        )
        self.assertEqual(project_archive_entities(receipt, {
            "response": [{"league": "Cup", "season": "2026", "place": "Winner"}],
        }), 0)

    def test_api_live_fixture_refreshes_real_details_and_expires(self):
        from provider_data.archive_plan import _utc_today
        from provider_data.archive_budget import is_live
        enqueue(self.api, "/fixtures", {"live": "all"}, priority=0)
        task = ProviderArchiveTask.objects.get(
            provider=self.api, endpoint="/fixtures",
        )
        row = {"fixture": {
            "id": 99101, "date": _utc_today().isoformat() + "T12:00:00+00:00",
            "status": {"short": "1H"},
        }, "teams": {
            "home": {"id": 4}, "away": {"id": 5},
        }}
        with patch.dict("os.environ", {
            "MAGICSCORE_ARCHIVE_LIVE_DETAILS": "1",
        }):
            expand(self.api, task, {"response": [row]})
            details = list(ProviderArchiveTask.objects.filter(
                provider=self.api, resource_kind="live_detail",
                resource_id="99101",
            ))
            self.assertEqual(
                {item.endpoint for item in details}, {
                    "/fixtures/events", "/fixtures/lineups",
                    "/fixtures/statistics", "/fixtures/players",
                },
            )
            self.assertTrue(all(x.priority == 2 for x in details))
            self.assertTrue(all(x.refresh_seconds == 600 for x in details))
            self.assertTrue(all(is_live(x) for x in details))
            expand(self.api, task, {"response": []})
            for item in details:
                item.refresh_from_db()
                self.assertEqual(item.refresh_seconds, 0)
                self.assertFalse(is_live(item))

    def test_bsd_live_event_polls_match_stats_and_finishes(self):
        from provider_data.archive_budget import is_live
        enqueue(self.bsd, "/events/live/", {}, priority=0)
        task = ProviderArchiveTask.objects.get(
            provider=self.bsd, endpoint="/events/live/",
        )
        with patch.dict("os.environ", {
            "MAGICSCORE_ARCHIVE_LIVE_DETAILS": "1",
        }):
            expand(self.bsd, task, {"results": [{"id": 99102}]})
            details = list(ProviderArchiveTask.objects.filter(
                provider=self.bsd, resource_kind="live_detail",
                resource_id="99102",
            ))
            self.assertEqual(len(details), 5)
            self.assertTrue(all(is_live(x) for x in details))
            expand(self.bsd, task, {"results": []})
            self.assertEqual(ProviderArchiveTask.objects.filter(
                provider=self.bsd, resource_kind="live_detail",
                refresh_seconds=0, resource_id="99102",
            ).count(), 5)

    def test_paid_live_score_refresh_is_120_seconds_not_only_a_reserve(self):
        from provider_data.archive_plan import _refresh_seconds
        with patch.dict("os.environ", {
            "MAGICSCORE_ARCHIVE_LIVE_DETAILS": "1",
        }):
            self.assertEqual(_refresh_seconds(
                self.api, "/fixtures", {"live": "all"},
            ), 120)
            self.assertEqual(_refresh_seconds(
                self.bsd, "/events/live/", {},
            ), 120)
            self.assertEqual(_refresh_seconds(
                self.api, "/fixtures/events", {"fixture": 123},
            ), 0)
            enqueue(self.api, "/fixtures", {"live": "all"}, kind="live")
            enqueue(self.bsd, "/events/live/", {}, kind="index")
        self.assertEqual(ProviderArchiveTask.objects.get(
            provider=self.api, endpoint="/fixtures",
        ).refresh_seconds, 120)
        self.assertEqual(ProviderArchiveTask.objects.get(
            provider=self.bsd, endpoint="/events/live/",
        ).refresh_seconds, 120)

    def test_full_archive_refuses_network_when_disk_is_low(self):
        enqueue(self.api, "/countries", {})
        with patch.dict("os.environ", {
            "API_FOOTBALL_API_KEY": "test-only",
        }), patch(
            "provider_data.archive_runner._disk_safe_for_archive",
            return_value=False,
        ):
            result = run(self.api, max_requests=1, pause_seconds=0)
        self.assertEqual(result["requests"], 0)
        self.assertEqual(result["status"], "DISK_LOW")
        self.assertEqual(ProviderArchiveReceipt.objects.count(), 0)

    def test_calendar_date_rollover_stops_old_polling(self):
        from provider_data.archive_plan import (
            _utc_today, seed_future_calendar, reprioritize_date_backlog,
        )
        today = _utc_today()
        yesterday = today - timedelta(days=1)
        seed(self.api, start=yesterday, end=today)
        seed_future_calendar(self.api, today=today, days=1)
        previous = ProviderArchiveTask.objects.get(
            provider=self.api, endpoint="/fixtures",
            params={"date": yesterday.isoformat()},
        )
        ProviderArchiveTask.objects.filter(pk=previous.pk).update(
            refresh_seconds=300,
        )
        reprioritize_date_backlog(self.api, today=today)
        previous.refresh_from_db()
        self.assertEqual(previous.refresh_seconds, 0)

        future = ProviderArchiveTask.objects.get(
            provider=self.api, endpoint="/fixtures",
            params={"date": (today + timedelta(days=1)).isoformat()},
        )
        self.assertEqual(future.refresh_seconds, 86400)
        tomorrow = today + timedelta(days=1)
        with patch("provider_data.archive_plan._utc_today", return_value=tomorrow):
            reprioritize_date_backlog(self.api, today=tomorrow)
        future.refresh_from_db()
        self.assertEqual(future.refresh_seconds, 300)
        self.assertEqual(future.priority, 6)

    def test_future_schedule_skips_unavailable_details_until_kickoff(self):
        from provider_data.archive_plan import _utc_today
        enqueue(self.api, "/fixtures", {"date": _utc_today().isoformat()})
        task = ProviderArchiveTask.objects.get(
            provider=self.api, endpoint="/fixtures",
        )
        future_row = {"fixture": {
            "id": 100500,
            "date": (_utc_today() + timedelta(days=1)).isoformat()
            + "T12:00:00+00:00",
            "status": {"short": "NS"},
        }, "teams": {
            "home": {"id": 4}, "away": {"id": 5},
        }}
        expand(self.api, task, {"response": [future_row]})
        self.assertFalse(ProviderArchiveTask.objects.filter(
            provider=self.api, endpoint="/fixtures/statistics",
            params={"fixture": 100500},
        ).exists())
        future_row["fixture"]["date"] = (
            _utc_today() - timedelta(days=1)
        ).isoformat() + "T12:00:00+00:00"
        future_row["fixture"]["status"]["short"] = "FT"
        expand(self.api, task, {"response": [future_row]})
        self.assertTrue(ProviderArchiveTask.objects.filter(
            provider=self.api, endpoint="/fixtures/statistics",
            params={"fixture": 100500},
        ).exists())

    def test_paid_calendar_can_seed_full_90_days(self):
        from provider_data.archive_plan import seed_future_calendar, _utc_today
        with patch.dict("os.environ", {
            "MAGICSCORE_ARCHIVE_FUTURE_DAYS": "90",
        }):
            self.assertEqual(seed_future_calendar(self.api), 90)
            self.assertTrue(ProviderArchiveTask.objects.filter(
                provider=self.api, endpoint="/fixtures",
                params={"date": (_utc_today() + timedelta(days=90)).isoformat()},
            ).exists())

    def test_live_stats_retries_early_404_once_never_403(self):
        enqueue(self.api, "/fixtures/statistics", {"fixture": 7021},
                kind="fixture", resource_id=7021)
        task = ProviderArchiveTask.objects.get(
            provider=self.api, endpoint="/fixtures/statistics",
        )
        task.status, task.last_http_status = "blocked", 404
        task.save(update_fields=("status", "last_http_status"))
        with patch.dict("os.environ", {
            "MAGICSCORE_ARCHIVE_LIVE_DETAILS": "1",
        }):
            enqueue(
                self.api, "/fixtures/statistics", {"fixture": 7021},
                resource_id=7021, live_detail=True,
            )
            task.refresh_from_db()
            self.assertEqual(task.status, "pending")
            self.assertEqual(task.resource_kind, "live_detail")
            task.status, task.last_http_status = "blocked", 404
            task.save(update_fields=("status", "last_http_status"))
            enqueue(
                self.api, "/fixtures/statistics", {"fixture": 7021},
                resource_id=7021, live_detail=True,
            )
            task.refresh_from_db()
            self.assertEqual(task.status, "blocked")

            enqueue(self.api, "/fixtures/events", {"fixture": 7022},
                    kind="fixture", resource_id=7022)
            forbidden = ProviderArchiveTask.objects.get(
                provider=self.api, endpoint="/fixtures/events",
            )
            forbidden.status, forbidden.last_http_status = "blocked", 403
            forbidden.save(update_fields=("status", "last_http_status"))
            enqueue(self.api, "/fixtures/events", {"fixture": 7022},
                    resource_id=7022, live_detail=True)
            forbidden.refresh_from_db()
            self.assertEqual(forbidden.status, "blocked")

    def test_paid_match_live_budget_excludes_live_bookmaker_odds(self):
        from provider_data.archive_budget import is_live
        enqueue(self.api, "/odds/live", {})
        enqueue(self.api, "/fixtures", {"live": "all"})
        odds = ProviderArchiveTask.objects.get(
            provider=self.api, endpoint="/odds/live",
        )
        match = ProviderArchiveTask.objects.get(
            provider=self.api, endpoint="/fixtures",
        )
        with patch.dict("os.environ", {
            "MAGICSCORE_ARCHIVE_LIVE_DAILY_MAX": "2500",
        }):
            self.assertFalse(is_live(odds))
            self.assertTrue(is_live(match))
        with patch.dict("os.environ", {
            "MAGICSCORE_ARCHIVE_LIVE_DAILY_MAX": "500",
        }):
            self.assertTrue(is_live(odds))

    def test_api_archive_charges_the_existing_legacy_ledger_once(self):
        import tempfile
        from pathlib import Path
        from datetime import datetime, timezone as UTC
        enqueue(self.api, "/countries", {})
        with tempfile.TemporaryDirectory() as dirname:
            ledger = Path(dirname) / "provider_quota.json"
            ledger.write_text(json.dumps({
                "day": datetime.now(UTC.utc).date().isoformat(),
                "remaining": 1200, "used": {"odds": 600, "odds_retry": 1800, "odds_m20": 1200},
            }))
            with patch.dict("os.environ", {
                "API_FOOTBALL_API_KEY": "test-only",
                # This test deliberately models the legacy 7,500 tier.
                # An operator's paid 75k environment must not change it.
                "API_FOOTBALL_DAILY_LIMIT": "7500",
                "API_FOOTBALL_QUOTA_LEDGER": str(ledger),
                "MAGICSCORE_ARCHIVE_LIVE_DAILY_MAX": "500",
                "MAGICSCORE_ARCHIVE_SHARE_LEGACY_LEDGER": "1",
            }):
                result = run(
                    self.api, max_requests=1, pause_seconds=0,
                    request_fn=lambda *a, **k: fake_http(
                        200, b'{"response":[],"errors":[]}',
                        {"x-ratelimit-requests-limit": "7500",
                         "x-ratelimit-requests-remaining": "1199"},
                    ),
                )
            state = json.loads(ledger.read_text())
            self.assertEqual(result["requests"], 1)
            self.assertEqual(state["used"]["full_archive"], 1)
            self.assertEqual(state["remaining"], 1199)
            self.assertNotIn("quota_header_hold", state)

    def test_shared_archive_preserves_unused_match_center_and_provider_safety(self):
        import tempfile
        from pathlib import Path
        from datetime import datetime, timezone as UTC
        from provider_data.archive_budget import debit
        from data_collector.api_football.quota import DailyQuota

        enqueue(self.api, "/countries", {})
        task = ProviderArchiveTask.objects.get(
            provider=self.api, endpoint="/countries",
        )
        with tempfile.TemporaryDirectory() as directory:
            ledger_path = Path(directory) / "provider_quota.json"
            ledger_path.write_text(json.dumps({
                "day": datetime.now(UTC.utc).date().isoformat(),
                "remaining": 1150, "used": {"odds": 600, "odds_retry": 1800, "odds_m20": 1200},
            }))
            with patch.dict(os.environ, {
                "API_FOOTBALL_QUOTA_LEDGER": str(ledger_path),
                "MAGICSCORE_ARCHIVE_SHARE_LEGACY_LEDGER": "1",
                "MAGICSCORE_ARCHIVE_LIVE_DAILY_MAX": "500",
                "API_FOOTBALL_DAILY_LIMIT": "7500",
            }):
                # Exactly 500 account headroom plus 650 unspent
                # Match Center slots belongs to LIVE, not full_archive.
                self.assertEqual(debit(task), (False, "MATCH_CENTER_RESERVE"))
                state = json.loads(ledger_path.read_text())
                self.assertNotIn("full_archive", state["used"])

                # After a real Match Center debit, the protected portion
                # shrinks by the SAME actual usage, never prematurely.
                with DailyQuota(
                    ledger_path, "match_center", {"match_center": 650},
                ).state() as state:
                    state["used"]["match_center"] = 100
                self.assertEqual(debit(task), (True, "OK"))
                state = json.loads(ledger_path.read_text())
                self.assertEqual(state["remaining"], 1149)
                self.assertEqual(state["used"]["full_archive"], 1)

                # An authoritative provider header can veto archival even
                # when the legacy JSON counter is optimistic.
                from provider_data.archive_models import ProviderArchiveDayUsage
                ProviderArchiveDayUsage.objects.filter(
                    day=timezone.now().date(), scope="api_football",
                ).update(upstream_remaining=949)
                self.assertEqual(debit(task), (False, "MATCH_CENTER_RESERVE"))

    def test_archive_cannot_steal_odds_headroom_that_match_center_needs(self):
        import tempfile
        from pathlib import Path
        from datetime import datetime, timezone as UTC
        from provider_data.archive_budget import debit
        from data_collector.api_football.quota import DailyQuota

        enqueue(self.api, "/countries", {})
        task = ProviderArchiveTask.objects.get(
            provider=self.api, endpoint="/countries",
        )
        with tempfile.TemporaryDirectory() as directory:
            ledger_path = Path(directory) / "provider_quota.json"
            ledger_path.write_text(json.dumps({
                "day": datetime.now(UTC.utc).date().isoformat(),
                "remaining": 4000, "used": {},
            }))
            with patch.dict(os.environ, {
                "API_FOOTBALL_QUOTA_LEDGER": str(ledger_path),
                "MAGICSCORE_ARCHIVE_SHARE_LEGACY_LEDGER": "1",
                "MAGICSCORE_ARCHIVE_LIVE_DAILY_MAX": "500",
                "API_FOOTBALL_DAILY_LIMIT": "7500",
            }):
                # 500 safety + 3600 unspent odds + 650 Match Center.
                self.assertEqual(debit(task), (False, "MATCH_CENTER_RESERVE"))
                with DailyQuota(
                    ledger_path, "match_center", {"match_center": 650},
                ).state() as state:
                    state["used"]["odds_m20"] = 1200
                # After genuine previously-accounted odds usage, lower
                # reservation is available, without ever resetting counts.
                self.assertEqual(debit(task), (True, "OK"))
                self.assertEqual(json.loads(ledger_path.read_text())["remaining"], 3999)

    def test_shared_archive_honors_existing_provider_header_hold(self):
        import tempfile
        from pathlib import Path
        from datetime import datetime, timezone as UTC
        from provider_data.archive_budget import debit

        enqueue(self.api, "/countries", {})
        task = ProviderArchiveTask.objects.get(
            provider=self.api, endpoint="/countries",
        )
        with tempfile.TemporaryDirectory() as directory:
            ledger_path = Path(directory) / "provider_quota.json"
            today = datetime.now(UTC.utc).date().isoformat()
            ledger_path.write_text(json.dumps({
                "day": today, "remaining": 7000, "used": {},
                "quota_header_hold": {
                    "day": today, "reason": "unexplained_drop_over_250",
                },
            }))
            with patch.dict(os.environ, {
                "API_FOOTBALL_QUOTA_LEDGER": str(ledger_path),
                "MAGICSCORE_ARCHIVE_SHARE_LEGACY_LEDGER": "1",
            }):
                self.assertEqual(debit(task), (False, "PROVIDER_HEADER_HOLD"))
            state = json.loads(ledger_path.read_text())
            self.assertEqual(state["remaining"], 7000)
            self.assertNotIn("full_archive", state["used"])

    def test_shared_archive_live_job_cannot_spend_match_center_reserve(self):
        import tempfile
        from pathlib import Path
        from datetime import datetime, timezone as UTC
        from provider_data.archive_budget import debit

        enqueue(self.api, "/fixtures", {"live": "all"})
        task = ProviderArchiveTask.objects.get(
            provider=self.api, endpoint="/fixtures",
        )
        with tempfile.TemporaryDirectory() as directory:
            ledger_path = Path(directory) / "provider_quota.json"
            ledger_path.write_text(json.dumps({
                "day": datetime.now(UTC.utc).date().isoformat(),
                "remaining": 1150, "used": {"odds": 600, "odds_retry": 1800, "odds_m20": 1200},
            }))
            with patch.dict(os.environ, {
                "API_FOOTBALL_QUOTA_LEDGER": str(ledger_path),
                "MAGICSCORE_ARCHIVE_SHARE_LEGACY_LEDGER": "1",
                "MAGICSCORE_ARCHIVE_LIVE_DAILY_MAX": "500",
                "API_FOOTBALL_DAILY_LIMIT": "7500",
            }):
                self.assertEqual(debit(task), (False, "MATCH_CENTER_RESERVE"))

    def test_paid_api_plan_requires_verified_status_to_upgrade_shared_ledger(self):
        import tempfile
        from pathlib import Path
        from datetime import datetime, timezone as UTC
        from data_collector.api_football.quota import DailyQuota

        enqueue(self.api, "/countries", {})
        enqueue(self.api, "/status", {}, priority=-10)
        with tempfile.TemporaryDirectory() as dirname:
            ledger = Path(dirname) / "provider_quota.json"
            old_day = (datetime.now(UTC.utc) - timedelta(days=1)).date().isoformat()
            ledger.write_text(json.dumps({
                "day": old_day, "remaining": 15, "used": {},
            }))
            env = {
                "API_FOOTBALL_API_KEY": "test-only",
                "API_FOOTBALL_DAILY_LIMIT": "75000",
                "API_FOOTBALL_QUOTA_LEDGER": str(ledger),
                "MAGICSCORE_ARCHIVE_SHARE_LEGACY_LEDGER": "1",
            }
            with patch.dict("os.environ", env):
                # Configuration alone must NOT grant 75,000 calls.
                with DailyQuota(ledger, "odds", {"odds": 500}).state() as state:
                    self.assertEqual(state["remaining"], 7500)
                result = run(
                    self.api, max_requests=1, pause_seconds=0,
                    request_fn=lambda *a, **k: fake_http(
                        200, b'{"get":"status","errors":[],"response":{"subscription":{"active":true},"requests":{"limit_day":75000,"current":1001}}}',
                        {"x-ratelimit-requests-limit": "75000",
                         "x-ratelimit-requests-remaining": "73999"},
                    ),
                )
                with DailyQuota(ledger, "odds", {"odds": 500}).state() as state:
                    self.assertEqual(state["remaining"], 73999)
                    self.assertEqual(state["confirmed_api_limit"], 75000)
                    self.assertEqual(state["quota_status_baselined_day"], datetime.now(UTC.utc).date().isoformat())
            self.assertEqual(result["success"], 1)
            self.assertEqual(json.loads(ledger.read_text())["used"]["full_archive"], 1)
            self.assertEqual(ProviderArchiveReceipt.objects.get(provider=self.api).endpoint, "/status")

    def test_paid_plan_not_promoted_by_old_provider_header(self):
        import tempfile
        from pathlib import Path
        from datetime import datetime, timezone as UTC

        enqueue(self.api, "/countries", {})
        with tempfile.TemporaryDirectory() as dirname:
            ledger = Path(dirname) / "provider_quota.json"
            ledger.write_text(json.dumps({
                "day": datetime.now(UTC.utc).date().isoformat(),
                "remaining": 1300, "used": {"odds": 600, "odds_retry": 1800, "odds_m20": 1200},
            }))
            with patch.dict("os.environ", {
                "API_FOOTBALL_API_KEY": "test-only",
                "API_FOOTBALL_DAILY_LIMIT": "75000",
                "API_FOOTBALL_QUOTA_LEDGER": str(ledger),
                "MAGICSCORE_ARCHIVE_LIVE_DAILY_MAX": "500",
                "MAGICSCORE_ARCHIVE_SHARE_LEGACY_LEDGER": "1",
            }):
                result = run(
                    self.api, max_requests=1, pause_seconds=0,
                    request_fn=lambda *a, **k: fake_http(
                        200, b'{"response":[],"errors":[]}',
                        {"x-ratelimit-requests-limit": "7500",
                         "x-ratelimit-requests-remaining": "1299"},
                    ),
                )
            state = json.loads(ledger.read_text())
            self.assertEqual(state["remaining"], 1300)
            self.assertEqual(result["requests"], 0)
            self.assertEqual(result["status"], "PROVIDER_TIER_UNVERIFIED")
            self.assertNotIn("confirmed_api_limit", state)
            self.assertFalse(ProviderArchiveReceipt.objects.filter(provider=self.api).exists())

    def test_paid_status_header_without_active_subscription_cannot_upgrade(self):
        import tempfile
        from pathlib import Path
        from datetime import datetime, timezone as UTC

        enqueue(self.api, "/status", {}, priority=-10)
        with tempfile.TemporaryDirectory() as dirname:
            ledger = Path(dirname) / "provider_quota.json"
            ledger.write_text(json.dumps({
                "day": datetime.now(UTC.utc).date().isoformat(),
                "remaining": 7500, "used": {},
            }))
            with patch.dict(os.environ, {
                "API_FOOTBALL_API_KEY": "test-only",
                "API_FOOTBALL_DAILY_LIMIT": "75000",
                "API_FOOTBALL_QUOTA_LEDGER": str(ledger),
                "MAGICSCORE_ARCHIVE_SHARE_LEGACY_LEDGER": "1",
            }):
                result = run(
                    self.api, max_requests=1, pause_seconds=0,
                    request_fn=lambda *a, **k: fake_http(
                        200, b'{"get":"status","errors":[],"response":{}}',
                        {"x-ratelimit-requests-limit": "75000",
                         "x-ratelimit-requests-remaining": "73999"},
                    ),
                )
            state = json.loads(ledger.read_text())
            self.assertEqual(result["requests"], 1)
            self.assertEqual(state["remaining"], 7499)
            self.assertNotIn("confirmed_api_limit", state)
            self.assertNotIn("quota_status_baselined_day", state)

    def test_paid_live_cap_reserves_2500_within_verified_api_quota(self):
        from provider_data.archive_models import ProviderArchiveDayUsage

        ProviderArchiveDayUsage.objects.create(
            day=timezone.now().date(), scope="live_all", requests=500,
        )
        ProviderArchiveDayUsage.objects.create(
            day=timezone.now().date(), scope="api_football",
            upstream_limit=75000, upstream_remaining=2500,
        )
        enqueue(self.api, "/fixtures", {"live": "all"}, priority=0)
        enqueue(self.api, "/countries", {}, priority=50)
        with patch.dict("os.environ", {
            "API_FOOTBALL_API_KEY": "test-only",
            "MAGICSCORE_ARCHIVE_LIVE_DAILY_MAX": "2500",
            "MAGICSCORE_ARCHIVE_SHARE_LEGACY_LEDGER": "0",
        }):
            run_result = run(
                self.api, max_requests=1, pause_seconds=0,
                request_fn=lambda *a, **k: fake_http(
                    200, b'{"response":[],"errors":[]}',
                    {"x-ratelimit-requests-limit": "75000",
                     "x-ratelimit-requests-remaining": "2499"},
                ),
            )
            self.assertEqual(run_result["success"], 1)
            # Only paid live traffic can touch the reserved 2,500.
            from provider_data.archive_budget import debit
            history = ProviderArchiveTask.objects.get(endpoint="/countries")
            allowed, reason = debit(history)
            self.assertFalse(allowed)
            self.assertEqual(reason, "LIVE_RESERVE")
        self.assertEqual(ProviderArchiveDayUsage.objects.get(
            scope="live_all",
        ).requests, 501)

    def test_bsd_unlimited_ignores_old_free_tier_day_counter(self):
        from provider_data.archive_models import ProviderArchiveDayUsage

        ProviderArchiveDayUsage.objects.create(
            day=timezone.now().date(), scope="bsd_football",
            upstream_remaining=0,
        )
        enqueue(self.bsd, "/leagues/", {})
        with patch.dict("os.environ", {
            "BSD_API_KEY": "test-only",
            "MAGICSCORE_BSD_UNLIMITED": "1",
        }):
            result = run(
                self.bsd, max_requests=1, pause_seconds=0,
                request_fn=lambda *a, **k: fake_http(
                    200, b'{"results":[],"next":null}',
                ),
            )
        self.assertEqual(result["success"], 1)
        self.assertIsNone(ProviderArchiveDayUsage.objects.get(
            scope="bsd_football",
        ).upstream_remaining)

    def test_paid_status_verification_works_inside_old_live_reserve(self):
        import tempfile
        from pathlib import Path
        from datetime import datetime, timezone as UTC
        from provider_data.archive_models import ProviderArchiveDayUsage
        from provider_data.archive_budget import debit

        enqueue(self.api, "/status", {}, priority=-10)
        enqueue(self.api, "/countries", {}, priority=10)
        status = ProviderArchiveTask.objects.get(
            provider=self.api, endpoint="/status",
        )
        countries = ProviderArchiveTask.objects.get(
            provider=self.api, endpoint="/countries",
        )
        ProviderArchiveDayUsage.objects.create(
            scope="api_football", day=datetime.now(UTC.utc).date(),
            requests=6909, upstream_limit=7500, upstream_remaining=248,
        )
        with tempfile.TemporaryDirectory() as directory:
            ledger = Path(directory) / "api_football_quota.json"
            ledger.write_text(json.dumps({
                "day": datetime.now(UTC.utc).date().isoformat(),
                "remaining": 0, "used": {},
            }))
            with patch.dict("os.environ", {
                "API_FOOTBALL_API_KEY": "test-only",
                "API_FOOTBALL_DAILY_LIMIT": "75000",
                "API_FOOTBALL_QUOTA_LEDGER": str(ledger),
                "MAGICSCORE_ARCHIVE_SHARE_LEGACY_LEDGER": "1",
                "MAGICSCORE_ARCHIVE_LIVE_DAILY_MAX": "2500",
            }):
                self.assertEqual(debit(countries), (False, "LIVE_RESERVE"))
                response = run(
                    self.api, max_requests=1, pause_seconds=0,
                    request_fn=lambda *a, **k: fake_http(
                        200, b'{"get":"status","errors":[],"response":{"subscription":{"active":true},"requests":{"limit_day":75000,"current":1}}}',
                        {"x-ratelimit-requests-limit": "75000",
                         "x-ratelimit-requests-remaining": "74999",
                         "x-ratelimit-limit": "450",
                         "x-ratelimit-remaining": "449"},
                    ),
                )
                self.assertEqual(response["success"], 1)
                self.assertEqual(response["requests"], 1)
                self.assertEqual(
                    ProviderArchiveDayUsage.objects.get(
                        scope="api_football",
                    ).upstream_limit, 75000,
                )
                # Verification unlocks paid capacity, but the 2026-10-19
                # player-first rollout no longer allows generic history to
                # consume the protected 48k players / 4k calendar shares.
                from data_collector.api_football.paid_quota_policy import (
                    START_DAY,
                )
                if datetime.now(UTC.utc).date() >= START_DAY:
                    self.assertEqual(
                        debit(countries),
                        (False, "PLAYER_CALENDAR_RESERVE"),
                    )
                else:
                    self.assertEqual(debit(countries), (True, "OK"))
                self.assertEqual(json.loads(ledger.read_text())["quota_status_baselined_day"], datetime.now(UTC.utc).date().isoformat())
            self.assertEqual(
                json.loads(ledger.read_text())["confirmed_api_limit"], 75000,
            )
        self.assertEqual(
            ProviderArchiveReceipt.objects.get(
                task=status,
            ).body_bytes(), b'{"get":"status","errors":[],"response":{"subscription":{"active":true},"requests":{"limit_day":75000,"current":1}}}',
        )

    def test_old_plan_status_cannot_override_paid_live_reserve(self):
        from provider_data.archive_models import ProviderArchiveDayUsage
        from provider_data.archive_budget import debit

        enqueue(self.api, "/status", {})
        status = ProviderArchiveTask.objects.get(
            provider=self.api, endpoint="/status",
        )
        ProviderArchiveDayUsage.objects.create(
            scope="api_football", day=timezone.now().date(),
            upstream_limit=7500, upstream_remaining=248,
        )
        with patch.dict("os.environ", {
            "API_FOOTBALL_DAILY_LIMIT": "7500",
            "MAGICSCORE_ARCHIVE_LIVE_DAILY_MAX": "2500",
            "MAGICSCORE_ARCHIVE_SHARE_LEGACY_LEDGER": "0",
        }):
            self.assertEqual(debit(status), (False, "LIVE_RESERVE"))

    def test_nonlive_uses_only_actual_remainder_after_live_reserve(self):
        from provider_data.archive_models import ProviderArchiveDayUsage
        enqueue(self.api, "/leagues", {})
        historical = ProviderArchiveTask.objects.get(
            provider=self.api, endpoint="/leagues",
        )
        ProviderArchiveDayUsage.objects.create(
            day=timezone.now().date(), scope="api_football",
            requests=100, upstream_remaining=250, upstream_limit=7500,
        )
        with patch.dict("os.environ", {
            "API_FOOTBALL_API_KEY": "test-only",
            "MAGICSCORE_ARCHIVE_SHARE_LEGACY_LEDGER": "0",
        }):
            paused = run(
                self.api, max_requests=1, pause_seconds=0,
                request_fn=lambda *a, **k: self.fail(
                    "Backfill must not spend the protected live headroom"
                ),
            )
        self.assertEqual(paused["status"], "LIVE_RESERVE")
        self.assertEqual(paused["requests"], 0)
        historical.refresh_from_db()
        self.assertEqual(historical.status, "pending")

        enqueue(self.api, "/fixtures", {"live": "all"}, priority=0)
        with patch.dict("os.environ", {
            "API_FOOTBALL_API_KEY": "test-only",
            "MAGICSCORE_ARCHIVE_SHARE_LEGACY_LEDGER": "0",
        }):
            live = run(
                self.api, max_requests=1, pause_seconds=0,
                request_fn=lambda *a, **k: fake_http(
                    200, b'{"response":[],"errors":[]}',
                    {"x-ratelimit-requests-limit": "7500",
                     "x-ratelimit-requests-remaining": "249"},
                ),
            )
        self.assertEqual(live["success"], 1)
        self.assertEqual(ProviderArchiveDayUsage.objects.get(
            scope="live_all",
        ).requests, 1)

    def test_live_cap_500_is_shared_between_providers(self):
        from provider_data.archive_models import ProviderArchiveDayUsage
        ProviderArchiveDayUsage.objects.create(
            scope="live_all", day=timezone.now().date(), requests=500,
        )
        enqueue(self.api, "/fixtures", {"live": "all"}, priority=0)
        enqueue(self.bsd, "/events/live/", priority=0)
        for provider, key in (
            (self.api, "API_FOOTBALL_API_KEY"),
            (self.bsd, "BSD_API_KEY"),
        ):
            with patch.dict("os.environ", {
                key: "test-only",
                "MAGICSCORE_ARCHIVE_LIVE_DAILY_MAX": "500",
                # This regression covers the legacy metered BSD/free mode.
                # Paid BSD Unlimited is verified separately below.
                "MAGICSCORE_BSD_UNLIMITED": "0",
                "MAGICSCORE_ARCHIVE_SHARE_LEGACY_LEDGER": "0",
            }):
                result = run(
                    provider, max_requests=1, pause_seconds=0,
                    request_fn=lambda *a, **k: self.fail(
                        "No live HTTP is permitted after 500 attempts"
                    ),
                )
            self.assertEqual(result["status"], "LIVE_DAILY_500")
            self.assertEqual(result["requests"], 0)
        self.assertEqual(ProviderArchiveReceipt.objects.count(), 0)

    def test_api_referees_are_never_scheduled_and_old_tasks_skipped(self):
        from io import StringIO
        from django.core.management import call_command
        fixture_task = ProviderArchiveTask.objects.create(
            provider=self.api, endpoint="/leagues", params={},
            request_hash=task_key("/leagues", {}),
        )
        expand(self.api, fixture_task, {"response": [{
            "league": {"id": 39}, "seasons": [{"year": 2026}],
        }]})
        self.assertFalse(ProviderArchiveTask.objects.filter(
            provider=self.api, endpoint="/referees",
        ).exists())
        invalid = ProviderArchiveTask.objects.create(
            provider=self.api, endpoint="/referees",
            params={"league": 39, "season": 2026},
            request_hash=task_key(
                "/referees", {"league": 39, "season": 2026},
            ),
        )
        stale_live = ProviderArchiveTask.objects.create(
            provider=self.api, endpoint="/odds/live", params={"fixture": 8},
            request_hash=task_key("/odds/live", {"fixture": 8}),
            refresh_seconds=60,
        )
        out = StringIO()
        call_command(
            "collect_provider_full_archive", "--provider", "api_football",
            "--repair-known-blocks", "--apply", stdout=out,
        )
        invalid.refresh_from_db()
        stale_live.refresh_from_db()
        self.assertEqual(invalid.status, "skipped")
        self.assertEqual(stale_live.status, "skipped")
        self.assertIn("INVALID_REFEREE_SKIPPED=1", out.getvalue())

    def test_october_first_backfill_dates_are_deterministic(self):
        self.assertGreater(seed(
            self.api, start=START_DATE, end=date(2026, 10, 2),
        ), 0)
        dates = sorted(ProviderArchiveTask.objects.filter(
            provider=self.api, endpoint="/fixtures",
        ).exclude(params={"live": "all"}).values_list("params", flat=True),
            key=str)
        self.assertEqual(len(dates), 2)
        self.assertEqual(
            {d["date"] for d in dates},
            {"2026-10-01", "2026-10-02"},
        )
        self.assertEqual(seed(
            self.api, start=START_DATE, end=date(2026, 10, 2),
        ), 0)

    def test_invalid_api_live_bookmaker_endpoint_is_never_seeded(self):
        from provider_data.archive_runner import _transport
        from provider_data.archive_plan import API_STATIC
        self.assertNotIn("/odds/live/bookmakers", API_STATIC)
        self.assertIn("/odds/live/bets", API_STATIC)
        self.assertIn("/odds/mapping", API_STATIC)
        with patch.dict("os.environ", {"BSD_API_KEY": "test-only"}):
            url, headers = _transport(self.bsd, "/__openapi__", {})
        self.assertEqual(url, "https://sports.bzzoiro.com/api/schema/")
        self.assertTrue(headers["Authorization"].startswith("Token "))

    def test_bsd_catalog_and_date_seeding(self):
        # Explicit legacy complete archive, not the paid CURRENT_ONLY
        # environment of a real workstation executing this test suite.
        with patch.dict(os.environ, {"MAGICSCORE_ARCHIVE_CURRENT_ONLY": "0"}):
            seed(self.bsd, start=START_DATE, end=START_DATE)
        endpoints = set(ProviderArchiveTask.objects.filter(
            provider=self.bsd,
        ).values_list("endpoint", flat=True))
        for name in ("/__openapi__", "/leagues/", "/players/",
                     "/managers/", "/referees/", "/venues/",
                     "/transfers/", "/events/"):
            self.assertIn(name, endpoints)
        self.assertTrue(ProviderArchiveTask.objects.filter(
            provider=self.bsd, endpoint="/events/",
            params={"limit": 200, "offset": 0,
                    "date_from": "2026-10-01"},
        ).exists())
        self.assertFalse(ProviderArchiveTask.objects.filter(
            provider=self.bsd, endpoint="/events/",
            params={"limit": 200, "offset": 0},
        ).exists())

    def test_all_json_fields_and_original_bytes_are_preserved(self):
        original = b'{"player":{"id":276,"nationality":"Brazil","age":32,"height":"175 cm","weight":"68 kg","new_vendor_field":{"a":false}},"not_modified":null} '
        enqueue(self.api, "/players/profiles", {"player": 276})
        with patch.dict("os.environ", {"API_FOOTBALL_API_KEY": "test-only"}):
            result = run(
                self.api, max_requests=1, pause_seconds=0,
                request_fn=lambda *a, **k: fake_http(200, original),
            )
        self.assertEqual(result["receipts"], 1)
        self.assertEqual(result["success"], 1)
        receipt = ProviderArchiveReceipt.objects.get()
        self.assertEqual(receipt.body_bytes(), original)
        self.assertEqual(receipt.json()["player"]["weight"], "68 kg")
        self.assertIs(receipt.json()["player"]["new_vendor_field"]["a"], False)
        self.assertEqual(receipt.raw_body_size, len(original))
        self.assertEqual(gzip.decompress(bytes(receipt.raw_body_gzip)), original)
        self.assertEqual(receipt.observed_at.date(), timezone.now().date())

    def test_complete_player_profile_is_queryable_as_jsonb(self):
        from provider_data.archive_models import ProviderArchiveEntityObservation
        enqueue(self.api, "/players/profiles", {"player": 276})
        payload = {
            "get": "players/profiles", "paging": {"current": 1, "total": 1},
            "response": [{"player": {
                "id": 276, "firstname": "Neymar",
                "birth": {"place": "Mogi das Cruzes", "country": "Brazil"},
                "nationality": "Brazil", "height": "175 cm",
                "weight": "68 kg", "photo": "https://media.api-sports.io/football/players/276.png",
                "unexpected_future_field": {"keep": True},
            }}],
        }
        with patch.dict("os.environ", {"API_FOOTBALL_API_KEY": "test-only"}):
            result = run(
                self.api, max_requests=1, pause_seconds=0,
                request_fn=lambda *a, **k: fake_http(
                    200, json.dumps(payload).encode(),
                ),
            )
        self.assertEqual(result["success"], 1)
        item = ProviderArchiveEntityObservation.objects.get(
            provider=self.api, entity_type="player", external_id="276",
        )
        self.assertEqual(item.data["player"]["height"], "175 cm")
        self.assertEqual(item.data["player"]["weight"], "68 kg")
        self.assertEqual(item.data["player"]["nationality"], "Brazil")
        self.assertEqual(
            item.data["player"]["unexpected_future_field"], {"keep": True},
        )

    def test_repair_requeues_only_bsd_302_schema_not_paid_or_api_errors(self):
        from io import StringIO
        from django.core.management import call_command

        for provider, endpoint, status in (
            (self.bsd, "/__openapi__", 302),
            (self.bsd, "/odds/best/", 403),
            (self.api, "/odds/live/bookmakers", 200),
        ):
            params = {} if status != 403 else {"limit": 200, "offset": 0}
            ProviderArchiveTask.objects.create(
                provider=provider, endpoint=endpoint, params=params,
                request_hash=task_key(endpoint, params),
                status="blocked", last_http_status=status,
                last_error=f"HTTP_{status}",
            )
        out = StringIO()
        call_command(
            "collect_provider_full_archive", "--provider", "all",
            "--repair-known-blocks", "--apply", stdout=out,
        )
        self.assertIn("REQUEUED_SCHEMA_302=1", out.getvalue())
        self.assertEqual(
            ProviderArchiveTask.objects.get(
                provider=self.bsd, endpoint="/__openapi__",
            ).status, "pending",
        )
        self.assertEqual(
            ProviderArchiveTask.objects.get(
                provider=self.bsd, endpoint="/odds/best/",
            ).status, "blocked",
        )
        self.assertEqual(
            ProviderArchiveTask.objects.get(
                provider=self.api, endpoint="/odds/live/bookmakers",
            ).status, "blocked",
        )

    def test_provider_rate_limit_stops_but_saves_entire_error_reply(self):
        enqueue(self.bsd, "/leagues/", {"limit": 200, "offset": 0})
        enqueue(self.bsd, "/teams/", {"limit": 200, "offset": 0})
        body = b'{"code":"rate_limited","detail":"retry in 60s"}'
        with patch.dict("os.environ", {"BSD_API_KEY": "test-only"}):
            result = run(
                self.bsd, max_requests=0, pause_seconds=0,
                request_fn=lambda *a, **k: fake_http(
                    429, body, {"Retry-After": "60"},
                ),
            )
        self.assertEqual(result["status"], "PROVIDER_429")
        self.assertEqual(result["requests"], 1)
        self.assertEqual(ProviderArchiveReceipt.objects.count(), 1)
        self.assertEqual(
            ProviderArchiveReceipt.objects.first().body_bytes(), body,
        )
        task = ProviderArchiveTask.objects.get(status="retry")
        self.assertGreater(task.not_before, timezone.now())

    def test_live_task_is_rescheduled_and_every_observation_is_new(self):
        with patch.dict("os.environ", {
            "MAGICSCORE_ARCHIVE_LIVE_DETAILS": "0",
        }):
            enqueue(self.api, "/fixtures", {"live": "all"})
        task = ProviderArchiveTask.objects.get(
            provider=self.api, endpoint="/fixtures",
        )
        self.assertEqual(task.refresh_seconds, 600)
        with patch.dict("os.environ", {"API_FOOTBALL_API_KEY": "test-only"}):
            first = run(
                self.api, max_requests=1, pause_seconds=0,
                request_fn=lambda *a, **k: fake_http(
                    200, b'{"get":"fixtures","errors":[],"response":[]}',
                ),
            )
        self.assertEqual(first["success"], 1)
        task.refresh_from_db()
        self.assertEqual(task.status, "pending")
        self.assertGreater(task.not_before, timezone.now())
        self.assertEqual(ProviderArchiveReceipt.objects.count(), 1)

    def test_api_http_200_application_error_is_archived_and_classified(self):
        enqueue(self.api, "/odds/live/bookmakers", {})
        body = b'{"get":"odds/live/bookmakers","errors":{"endpoint":"Invalid endpoint."},"response":[]}'
        with patch.dict("os.environ", {"API_FOOTBALL_API_KEY": "test-only"}):
            result = run(
                self.api, max_requests=1, pause_seconds=0,
                request_fn=lambda *a, **k: fake_http(200, body),
            )
        task = ProviderArchiveTask.objects.get(provider=self.api)
        self.assertEqual(result["blocked"], 1)
        self.assertEqual(task.status, "blocked")
        self.assertEqual(task.last_http_status, 200)
        self.assertEqual(task.last_error, "API_APPLICATION_ERROR_HTTP_200")
        self.assertEqual(
            ProviderArchiveReceipt.objects.get().body_bytes(), body,
        )

    def test_bsd_paid_odds_forbidden_preserved_not_retried(self):
        enqueue(self.bsd, "/odds/best/", {"limit": 200, "offset": 0})
        body = b'{"detail":"Available with Football Unlimited"}'
        with patch.dict("os.environ", {"BSD_API_KEY": "test-only"}):
            result = run(
                self.bsd, max_requests=1, pause_seconds=0,
                request_fn=lambda *a, **k: fake_http(403, body),
            )
        self.assertEqual(result["blocked"], 1)
        task = ProviderArchiveTask.objects.get(provider=self.bsd)
        self.assertEqual(task.status, "blocked")
        self.assertEqual(task.last_error, "HTTP_403_ACCESS_DENIED")
        self.assertEqual(
            ProviderArchiveReceipt.objects.get().body_bytes(), body,
        )

    def test_api_pages_and_entities_are_discovered_without_field_loss(self):
        task = ProviderArchiveTask.objects.create(
            provider=self.api, endpoint="/players",
            params={"team": 33, "season": 2026, "page": 1},
            request_hash=task_key("/players", {
                "team": 33, "season": 2026, "page": 1,
            }),
            resource_kind="team_season", resource_id="33",
        )
        payload = {
            "paging": {"current": 1, "total": 3},
            "response": [{"player": {
                "id": 276, "name": "Neymar", "nationality": "Brazil",
                "height": "175 cm", "weight": "68 kg",
            }, "statistics": [{"team": {"id": 33}}]}],
        }
        self.assertGreater(expand(self.api, task, payload), 0)
        self.assertTrue(ProviderArchiveTask.objects.filter(
            provider=self.api, endpoint="/players",
            params={"team": 33, "season": 2026, "page": 2},
        ).exists())
        next_page = ProviderArchiveTask.objects.get(
            provider=self.api, endpoint="/players",
            params={"team": 33, "season": 2026, "page": 2},
        )
        self.assertEqual(next_page.resource_kind, "team_season")
        self.assertEqual(next_page.resource_id, "33")
        from data_collector.api_football.paid_quota_policy import classify_task
        self.assertEqual(classify_task(next_page), "player")
        self.assertTrue(ProviderArchiveTask.objects.filter(
            provider=self.api, endpoint="/players/profiles",
            params={"player": 276},
        ).exists())
        self.assertTrue(ProviderArchiveTask.objects.filter(
            provider=self.api, endpoint="/transfers",
            params={"player": 276},
        ).exists())

    def test_pre_october_matches_are_not_expanded_and_finished_fixtures_are_not_live(self):
        enqueue(self.api, "/fixtures", {"date": "2026-10-01"})
        task = ProviderArchiveTask.objects.get(
            provider=self.api, endpoint="/fixtures",
        )
        expanded = expand(self.api, task, {"response": [{
            "fixture": {
                "id": 4320, "date": "2026-09-30T19:00:00+00:00",
                "status": {"short": "FT"},
            }, "teams": {"home": {"id": 9}, "away": {"id": 10}},
        }]})
        self.assertEqual(expanded, 0)
        self.assertFalse(ProviderArchiveTask.objects.filter(
            provider=self.api, endpoint="/fixtures/lineups",
        ).exists())
        expanded = expand(self.api, task, {"response": [{
            "fixture": {
                "id": 4321, "date": "2026-10-02T19:00:00+00:00",
                "status": {"short": "FT"},
            }, "teams": {"home": {"id": 9}, "away": {"id": 10}},
        }]})
        self.assertGreater(expanded, 0)
        self.assertFalse(ProviderArchiveTask.objects.filter(
            provider=self.api, endpoint="/odds/live",
            params={"fixture": 4321},
        ).exists())
        self.assertFalse(ProviderArchiveTask.objects.filter(
            provider=self.api, endpoint="/odds",
            params={"fixture": 4321},
        ).exists())
        self.assertTrue(ProviderArchiveTask.objects.filter(
            provider=self.api, endpoint="/fixtures/players",
            params={"fixture": 4321},
        ).exists())

    def test_bsd_old_fixture_does_not_generate_new_detail_requests(self):
        from provider_data.archive_plan import expand, task_key
        task = ProviderArchiveTask.objects.create(
            provider=self.bsd, endpoint="/events/",
            params={"date_from": "2026-10-01", "limit": 200, "offset": 0},
            request_hash=task_key("/events/", {
                "date_from": "2026-10-01", "limit": 200, "offset": 0,
            }),
            source_since=date(2026, 10, 1),
        )
        created = expand(self.bsd, task, {"results": [{
            "id": 99, "time": {"kickoff_at": "2026-09-30T20:00:00Z"},
        }]})
        self.assertEqual(created, 0)
        self.assertFalse(ProviderArchiveTask.objects.filter(
            provider=self.bsd, endpoint="/events/99/",
        ).exists())

    def test_bsd_event_expands_every_documented_subresource(self):
        task = ProviderArchiveTask.objects.create(
            provider=self.bsd, endpoint="/events/",
            params={"limit": 200, "offset": 0},
            request_hash=task_key("/events/", {"limit": 200, "offset": 0}),
        )
        payload = {"count": 1, "next": None, "results": [
            {"id": 223510, "weather": {"code": 1},
             "referee_id": 20, "venue_id": 19},
        ]}
        self.assertGreater(expand(self.bsd, task, payload), 10)
        for ep in (
            "/events/223510/", "/events/223510/stats/",
            "/events/223510/lineups/",
            "/events/223510/incidents/",
            "/events/223510/odds/comparison/",
        ):
            self.assertTrue(ProviderArchiveTask.objects.filter(
                provider=self.bsd, endpoint=ep,
            ).exists(), ep)

    def test_openapi_new_endpoint_is_discovered_without_hardcoded_parser(self):
        from provider_data.archive_models import ProviderArchiveReceipt
        schema = {
            "openapi": "3.1.0",
            "paths": {
                "/api/v2/teams/{id}/new-vendor-stat/": {
                    "get": {"parameters": [{
                        "name": "id", "in": "path", "required": True,
                    }]},
                },
                "/api/v2/new-global-reference/": {
                    "get": {"parameters": []},
                },
            },
        }
        openapi_task = ProviderArchiveTask.objects.create(
            provider=self.bsd, endpoint="/__openapi__", params={},
            request_hash=task_key("/__openapi__", {}),
        )
        import hashlib
        raw = json.dumps(schema).encode()
        ProviderArchiveReceipt.objects.create(
            provider=self.bsd, task=openapi_task,
            endpoint="/__openapi__", params={}, http_status=200,
            raw_body_gzip=gzip.compress(raw),
            raw_body_size=len(raw),
            raw_sha256=hashlib.sha256(raw).hexdigest(),
            payload_json_valid=True,
        )
        self.assertGreater(expand(self.bsd, openapi_task, schema), 0)
        self.assertTrue(ProviderArchiveTask.objects.filter(
            provider=self.bsd, endpoint="/new-global-reference/",
        ).exists())
        teams_task = ProviderArchiveTask.objects.create(
            provider=self.bsd, endpoint="/teams/", params={"limit": 200, "offset": 0},
            request_hash=task_key("/teams/", {"limit": 200, "offset": 0}),
        )
        expand(self.bsd, teams_task, {"results": [{"id": 755}]})
        self.assertTrue(ProviderArchiveTask.objects.filter(
            provider=self.bsd, endpoint="/teams/755/new-vendor-stat/",
        ).exists())

    def test_bsd_next_page_keeps_all_query_filters(self):
        task = ProviderArchiveTask.objects.create(
            provider=self.bsd, endpoint="/events/",
            params={"date_from": "2026-10-01", "limit": 200, "offset": 0},
            request_hash=task_key("/events/", {
                "date_from": "2026-10-01", "limit": 200, "offset": 0,
            }),
        )
        self.assertEqual(
            expand(self.bsd, task, {
                "results": [], "count": 800,
                "next": "https://sports.bzzoiro.com/api/v2/events/?date_from=2026-10-01&limit=200&offset=200",
            }), 1,
        )
        self.assertTrue(ProviderArchiveTask.objects.filter(
            provider=self.bsd, params={
                "date_from": "2026-10-01", "limit": "200", "offset": "200",
            },
        ).exists())


class ContemporaryProviderCollectionTests(TestCase):
    """Paid-source policies and modern fixture relevance; zero provider HTTP."""

    def setUp(self):
        self.api = Provider.objects.create(slug="api_football", name="API-Football")
        self.bsd = Provider.objects.create(slug="bsd_football", name="BSD")

    def test_paid_bsd_live_does_not_consume_api_archive_live_pool(self):
        from provider_data.archive_budget import debit
        from provider_data.archive_models import ProviderArchiveDayUsage

        day = timezone.now().date()
        ProviderArchiveDayUsage.objects.create(
            day=day, scope="live_all", requests=500, live_requests=500,
        )
        enqueue(self.bsd, "/events/live/", {}, kind="live")
        enqueue(self.api, "/fixtures", {"live": "all"}, kind="live")
        bsd = ProviderArchiveTask.objects.get(provider=self.bsd, endpoint="/events/live/")
        api = ProviderArchiveTask.objects.get(
            provider=self.api, endpoint="/fixtures", params={"live": "all"},
        )
        with patch.dict(os.environ, {
            "MAGICSCORE_BSD_UNLIMITED": "1",
            "MAGICSCORE_ARCHIVE_LIVE_DAILY_MAX": "500",
            "MAGICSCORE_ARCHIVE_SHARE_LEGACY_LEDGER": "0",
        }):
            self.assertEqual(debit(bsd), (True, "OK"))
            self.assertEqual(debit(api), (False, "LIVE_DAILY_500"))
        self.assertEqual(
            ProviderArchiveDayUsage.objects.get(day=day, scope="live_all").requests,
            500,
        )

    def test_bsd_background_cap_preserves_live(self):
        from provider_data.archive_budget import debit
        from provider_data.archive_models import ProviderArchiveDayUsage

        day = timezone.now().date()
        ProviderArchiveDayUsage.objects.create(
            day=day, scope="bsd_football", requests=501, live_requests=1,
        )
        enqueue(self.bsd, "/odds/", {"limit": "50", "offset": "100"})
        enqueue(self.bsd, "/events/live/", {}, kind="live")
        background = ProviderArchiveTask.objects.get(
            provider=self.bsd, endpoint="/odds/",
        )
        live = ProviderArchiveTask.objects.get(
            provider=self.bsd, endpoint="/events/live/",
        )
        with patch.dict(os.environ, {
            "MAGICSCORE_BSD_BACKGROUND_DAILY_MAX": "500",
            "MAGICSCORE_BSD_UNLIMITED": "1",
        }):
            self.assertEqual(
                debit(background), (False, "BSD_BACKGROUND_DAILY_BUDGET"),
            )
            self.assertEqual(debit(live), (True, "OK"))

    def test_paid_verified_api_75k_reserves_all_consumers_and_live_10k(self):
        from provider_data.archive_budget import _shared_match_center_floor
        from data_collector.api_football.archive_policy import BUDGETS

        state = {
            "confirmed_api_limit": 75000,
            "quota_status_baselined_day": timezone.now().date().isoformat(),
            "used": {},
        }
        self.assertEqual(
            _shared_match_center_floor(state),
            500 + sum(BUDGETS.values()) + 10000,
        )
        state["used"]["match_center"] = 1000
        self.assertEqual(
            _shared_match_center_floor(state),
            500 + sum(BUDGETS.values()) + 9000,
        )

    def test_current_only_defers_old_fixture_pages_without_erasing_them(self):
        from provider_data.archive_runner import _acquire

        today = timezone.now().date()
        old = (today - timedelta(days=12)).isoformat()
        recent = today.isoformat()
        enqueue(self.api, "/fixtures", {"date": old},
                kind="date", resource_id=old, priority=0)
        enqueue(self.api, "/fixtures", {"date": recent},
                kind="date", resource_id=recent, priority=10)
        with patch.dict(os.environ, {"MAGICSCORE_ARCHIVE_CURRENT_ONLY": "1"}):
            task = _acquire(self.api)
        self.assertEqual(task.params, {"date": recent})
        self.assertEqual(
            ProviderArchiveTask.objects.filter(
                provider=self.api, endpoint="/fixtures",
                params={"date": old}, status="pending",
            ).count(), 1,
        )

    def test_recent_seed_with_future_date_cursor_never_rewinds_history(self):
        from provider_data.archive_runner import _seed_through_today

        today = timezone.now().date()
        future = (today + timedelta(days=10)).isoformat()
        enqueue(self.bsd, "/events/", {
            "date_from": future, "date_to": future, "limit": 200, "offset": 0,
        }, kind="date", resource_id=future)
        _seed_through_today(self.bsd, today)
        dates = list(ProviderArchiveTask.objects.filter(
            provider=self.bsd, resource_kind="date",
        ).values_list("resource_id", flat=True))
        self.assertTrue(all(
            x >= (today - timedelta(days=2)).isoformat() for x in dates
        ))
        self.assertIn(today.isoformat(), dates)

    def test_current_only_bsd_seeds_useful_sources_not_worldwide_old_lists(self):
        today = timezone.now().date()
        with patch.dict(os.environ, {"MAGICSCORE_ARCHIVE_CURRENT_ONLY": "1"}):
            seed(self.bsd, start=today, end=today)
        names = set(ProviderArchiveTask.objects.filter(
            provider=self.bsd, resource_kind="index",
        ).values_list("endpoint", flat=True))
        self.assertTrue({"/events/live/", "/players/", "/teams/",
                         "/predictions/"}.issubset(names))
        self.assertNotIn("/transfers/", names)
        self.assertNotIn("/referees/", names)
        self.assertNotIn("/broadcasts/", names)

    def test_current_only_skips_openapi_global_pagination(self):
        from provider_data.archive_runner import _acquire

        enqueue(
            self.bsd, "/odds/", {"limit": "50", "offset": "100"},
            priority=-10, kind="openapi_get",
        )
        enqueue(self.bsd, "/events/live/", {}, priority=0, kind="live")
        with patch.dict(os.environ, {"MAGICSCORE_ARCHIVE_CURRENT_ONLY": "1"}):
            task = _acquire(self.bsd)
        self.assertEqual(task.endpoint, "/events/live/")
        self.assertEqual(
            ProviderArchiveTask.objects.get(
                provider=self.bsd, endpoint="/odds/",
            ).status,
            "pending",
        )

    def test_paid_enrichment_ignores_stale_free_tier_remaining_header(self):
        from provider_data.management.commands.collect_bsd_global_enrichment import (
            quota_remaining,
        )
        sample = {"RateLimit": '"football";r=0;t=3600'}
        with patch.dict(os.environ, {"MAGICSCORE_BSD_UNLIMITED": "0"}):
            self.assertEqual(quota_remaining(sample), 0)
        with patch.dict(os.environ, {"MAGICSCORE_BSD_UNLIMITED": "1"}):
            self.assertIsNone(quota_remaining(sample))
