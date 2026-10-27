"""Full 75k plan: 10k LIVE, 1k calendar, 6.3k research,
56.7k players, 1k safety. All provider calls are fake.
"""
import json
import os
from datetime import date, datetime, timedelta, timezone as utc
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone

from data_collector.api_football.quota import DailyQuota, QuotaPaused
from data_collector.api_football.paid_quota_policy import (
    START_DAY, PLAYER_TARGET, CALENDAR_TARGET, MATCH_CENTER,
    BUFFER, MIN_BUFFER, active, classify_task, share_floor, priority_floor,
)
from provider_data.archive_budget import debit, _shared_match_center_floor
from provider_data.archive_models import ProviderArchiveTask
from provider_data.archive_plan import enqueue
from provider_data.archive_runner import run
from provider_data.models import Provider


class PaidCareerAllocationTests(TestCase):
    def setUp(self):
        self.provider = Provider.objects.create(
            slug="api_football", name="API-Football",
        )
        self.day = timezone.now().astimezone(utc.utc).date().isoformat()

    def state(self, *, left=75000, used=None, verified=True):
        obj = {"day": self.day, "remaining": left, "used": used or {}}
        if verified:
            obj.update(confirmed_api_limit=75000,
                       quota_status_baselined_day=self.day)
        return obj

    def ledger(self, state, fn):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "quota.json"
            path.write_text(json.dumps(state))
            with patch.dict(os.environ, {
                "API_FOOTBALL_DAILY_LIMIT": "75000",
                "MAGICSCORE_ARCHIVE_SHARE_LEGACY_LEDGER": "1",
                "API_FOOTBALL_QUOTA_LEDGER": str(path),
                "API_FOOTBALL_API_KEY": "fake-only",
            }):
                result = fn(path)
            return result, json.loads(path.read_text())

    def task(self, path, params, kind, rid, priority=50):
        enqueue(self.provider, path, params, priority=priority,
                kind=kind, resource_id=str(rid))
        return ProviderArchiveTask.objects.get(
            provider=self.provider, endpoint=path, params=params,
        )

    def test_roadmap_totals_and_legacy_guarantee(self):
        state = self.state()
        self.assertEqual(START_DAY, date(2026, 10, 18))
        self.assertEqual(PLAYER_TARGET, 56700)
        self.assertEqual(CALENDAR_TARGET, 1000)
        self.assertEqual(MATCH_CENTER, 10000)
        self.assertEqual(BUFFER, 1000)
        self.assertEqual(MIN_BUFFER, 1000)
        self.assertEqual(share_floor(state), 75000)
        # P1 odds may use its own 600 share before the larger P2 player
        # reservation, but can never touch protected LIVE, P1 calendar
        # or the full 1k safety reserve.
        odds_floor = share_floor(state, exempt="odds")
        self.assertEqual(odds_floor, 74400)
        priority_odds_floor = priority_floor(state, "odds")
        self.assertEqual(priority_odds_floor, 17700)
        def check(path):
            quota = DailyQuota(path, "odds", {"odds": 600})
            with quota.state() as row:
                row["remaining"] = priority_odds_floor
            with self.assertRaises(QuotaPaused) as ex:
                quota.charge(0)
            self.assertEqual(ex.exception.reason, "daily_reserve")
            with quota.state() as row:
                row["remaining"] = priority_odds_floor + 1
            quota.charge(0)
        _, resulting = self.ledger(
            self.state(left=priority_odds_floor), check,
        )
        self.assertEqual(resulting["used"]["odds"], 1)
        self.assertEqual(resulting["remaining"], priority_odds_floor)

    def test_paid_tier_never_allows_old_500_safety_floor(self):
        state = self.state()
        with self.assertRaises(ValueError):
            share_floor(state, safety_buffer=500)
        self.assertEqual(BUFFER, MIN_BUFFER)
        # LIVE, other consumers, calendar, players and safety = 75k.
        self.assertEqual(share_floor(state), 75000)

    def test_real_2026_10_25_balance_releases_only_player_headroom(self):
        state = self.state(
            left=22615,
            used={"match_center": 3785, "odds": 600,
                  "player_career": 23132, "full_archive": 23132},
        )
        # The two recorded counters describe the same HTTP calls:
        # 'full_archive' is not another paid allocation.
        self.assertEqual(priority_floor(state, "player"), 13915)
        self.assertEqual(state["remaining"] - priority_floor(state, "player"), 8700)
        self.assertEqual(priority_floor(state, "live"), 7700)
        self.assertEqual(share_floor(state), 47483)

    def test_paid_priority_floors_reproduce_real_incident(self):
        state = self.state(
            left=27000,
            used={"player_career": 26413, "calendar": 0, "match_center": 0},
        )
        self.assertEqual(share_floor(state, exempt="match_center"), 38587)
        self.assertEqual(priority_floor(state, "live"), 8300)
        self.assertEqual(priority_floor(state, "calendar"), 17300)
        self.assertEqual(priority_floor(state, "player"), 18300)

    def test_live_spends_own_capped_share_even_if_player_shortfall(self):
        state = self.state(
            left=27000,
            used={"player_career": 26413, "match_center": 0},
        )
        def check(path):
            quota = DailyQuota(path, "match_center", {"match_center": 10000})
            _day, remaining = quota.charge(500)
            self.assertEqual(remaining, 26999)
            with quota.state() as row:
                row["remaining"] = 8300
            with self.assertRaises(QuotaPaused) as err:
                quota.charge(500)
            self.assertEqual(err.exception.reason, "daily_reserve")
        _, result = self.ledger(state, check)
        self.assertEqual(result["used"]["match_center"], 1)
        self.assertEqual(result["used"]["player_career"], 26413)

    def test_live_does_not_bypass_own_10k_limit(self):
        state = self.state(
            left=27000,
            used={"player_career": 26413, "match_center": 10000},
        )
        def check(path):
            quota = DailyQuota(path, "match_center", {"match_center": 10000})
            with self.assertRaises(QuotaPaused) as err:
                quota.charge(500)
            self.assertEqual(err.exception.reason, "consumer_daily_budget")
        self.ledger(state, check)

    def test_calendar_receives_its_thousand_when_players_spent_early(self):
        fixture = self.task(
            "/fixtures", {"date": self.day}, "date", self.day,
        )
        state = self.state(
            left=27000,
            used={"player_career": 26413, "match_center": 0, "calendar": 0},
        )
        def check(_):
            self.assertEqual(debit(fixture), (True, "OK"))
        _, result = self.ledger(state, check)
        self.assertEqual(result["remaining"], 26999)
        self.assertEqual(result["used"]["calendar"], 1)
        self.assertEqual(result["used"].get("match_center", 0), 0)

    def test_calendar_and_player_hard_limits_survive_priority(self):
        fixture = self.task(
            "/fixtures", {"date": self.day}, "date", self.day,
        )
        player = self.task(
            "/players", {"id": 563, "season": timezone.now().year},
            "player_season", 563,
        )
        def check(_):
            self.assertEqual(debit(fixture), (False, "CALENDAR_DAILY_BUDGET"))
            self.assertEqual(debit(player), (False, "PLAYER_DAILY_BUDGET"))
        state = self.state(
            left=23000,
            used={"calendar": 1000, "player_career": 56700},
        )
        self.ledger(state, check)

    def test_priority_does_not_override_daily_provider_hold(self):
        state = self.state(
            left=27000,
            used={"player_career": 26413},
        )
        state["quota_header_hold"] = {
            "day": self.day, "reason": "unexplained_drop_over_250",
        }
        def check(path):
            quota = DailyQuota(path, "match_center", {"match_center": 10000})
            with self.assertRaises(QuotaPaused) as err:
                quota.charge(500)
            self.assertEqual(err.exception.reason, "provider_header_anomaly")
        self.ledger(state, check)

    def test_oct18_paid_share_activates_only_after_authenticated_daily_status(self):
        now = datetime(2026, 10, 18, 12, 15, tzinfo=utc.utc)
        verified = {
            "day": "2026-10-18", "remaining": 68500, "used": {},
            "confirmed_api_limit": 75000,
            "quota_status_baselined_day": "2026-10-18",
        }
        self.assertTrue(active(verified, now=now))
        self.assertEqual(share_floor(verified, protect_players=False), 18300)
        self.assertFalse(active(
            {**verified, "quota_status_baselined_day": "2026-10-17"},
            now=now,
        ))
        self.assertFalse(active(
            {**verified, "confirmed_api_limit": 7500},
            now=now,
        ))
        self.assertFalse(active(
            {**verified, "quota_header_hold": {
                "day": "2026-10-18", "reason": "header_anomaly",
            }, "confirmed_api_limit": 7500},
            now=now,
        ))
        self.assertFalse(active(verified, now=now + timedelta(days=1)))

    def test_player_uses_56700_pool_without_touching_live(self):
        season = self.task(
            "/players", {"id": 563, "season": timezone.now().year},
            "player_season", 563,
        )
        generic = self.task("/countries", {}, "index", "global")
        floor = share_floor(self.state(), protect_players=False)
        self.assertEqual(floor, 18300)

        def check(_):
            self.assertEqual(debit(generic), (False, "PLAYER_CALENDAR_RESERVE"))
            self.assertEqual(debit(season), (True, "OK"))
            self.assertEqual(debit(season), (False, "PLAYER_CALENDAR_RESERVE"))
        _, resulting = self.ledger(self.state(left=floor + 1), check)
        self.assertEqual(resulting["remaining"], floor)
        self.assertEqual(resulting["used"]["player_career"], 1)
        self.assertEqual(resulting["used"]["full_archive"], 1)
        self.assertEqual(resulting["used"].get("match_center", 0), 0)

    def test_calendar_has_1000_separate_from_career(self):
        day = timezone.now().date().isoformat()
        fixture = self.task(
            "/fixtures", {"date": day}, "date", day,
        )
        base = share_floor(self.state(), protect_calendar=False)
        self.assertEqual(base, 74000)

        def check(_):
            self.assertEqual(debit(fixture), (True, "OK"))
            self.assertEqual(debit(fixture), (False, "CALENDAR_DAILY_BUDGET"))
        # P1 can take its reserved last request, but never exceed 1k even
        # when a large part of the P2 career reservation is unused.
        _, resulting = self.ledger(
            self.state(left=base + 1, used={"calendar": 999}), check,
        )
        self.assertEqual(resulting["used"]["calendar"], 1000)
        self.assertEqual(resulting["used"].get("player_career", 0), 0)

    def test_exact_player_identity_and_bulk_pagination(self):
        wrong = self.task(
            "/transfers", {"player": 999}, "player", 563,
        )
        good = self.task(
            "/players", {"team": 33, "season": 2026, "page": 2},
            "team_season", 33,
        )
        squad = self.task(
            "/players/squads", {"team": 66}, "team", 66,
        )
        self.assertEqual(classify_task(wrong), "other")
        self.assertEqual(classify_task(good), "player")
        self.assertEqual(classify_task(squad), "player")
        base = share_floor(self.state(), protect_players=False)
        def check(_):
            self.assertEqual(debit(wrong), (False, "PLAYER_CALENDAR_RESERVE"))
            self.assertEqual(debit(good), (True, "OK"))
            self.assertEqual(debit(squad), (False, "PLAYER_CALENDAR_RESERVE"))
        _, resulting = self.ledger(self.state(left=base + 1), check)
        self.assertEqual(resulting["used"]["player_career"], 1)

    def test_paid_share_requires_fresh_authenticated_status(self):
        state = self.state(verified=False)
        self.assertFalse(active(state))
        player = self.task(
            "/players/teams", {"player": 563}, "player", 563,
        )
        def check(path):
            self.assertEqual(
                debit(player), (False, "PROVIDER_TIER_UNVERIFIED"),
            )
            with self.assertRaises(QuotaPaused) as err:
                DailyQuota(path, "odds", {"odds": 600}).charge(0)
            self.assertEqual(err.exception.reason, "provider_tier_unverified")
        _, updated = self.ledger(state, check)
        self.assertNotIn("player_career", updated["used"])
        with patch(
            "data_collector.api_football.paid_quota_policy.START_DAY",
            date(2026, 10, 19),
        ):
            old = {
                "day": "2026-10-18", "remaining": 8289,
                "used": {"match_center": 1234},
                "confirmed_api_limit": 75000,
                "quota_status_baselined_day": "2026-10-18",
            }
            self.assertFalse(active(old))
            # Old-day production counters remain under their prior policy;
            # never recalculate them against a later UTC baseline.
            self.assertIsInstance(old["remaining"], int)

    def test_player_first_starts_in_protected_lane_without_generic_probe(self):
        self.task("/countries", {}, "index", "global", priority=1)
        player = self.task(
            "/players", {"id": 563, "season": timezone.now().year},
            "player_season", 563, priority=31,
        )
        floor = priority_floor(self.state(), "player")

        def fake_http(*args, **kwargs):
            import requests
            response = requests.Response()
            response.status_code = 200
            response._content = b'{"errors":[],"response":[]}'
            response.headers.update({
                "X-RateLimit-Requests-Limit": "75000",
                "X-RateLimit-Requests-Remaining": str(floor + 1),
            })
            return response

        def check(_):
            with patch.dict(os.environ, {"MAGICSCORE_ARCHIVE_PLAYER_FIRST": "1"}):
                with patch("requests.sessions.Session.request",
                           side_effect=AssertionError("Real HTTP forbidden")):
                    result = run(
                        self.provider, max_requests=1, pause_seconds=0,
                        request_fn=fake_http, auto_seed=False,
                    )
            self.assertEqual(result["requests"], 1)
            self.assertEqual(result["success"], 1)
            player.refresh_from_db()
            self.assertEqual(player.status, "done")
            generic = ProviderArchiveTask.objects.get(
                provider=self.provider, endpoint="/countries",
            )
            self.assertEqual(generic.attempts, 0)
        self.ledger(self.state(left=floor + 2), check)

    def test_runner_prefers_calendar_when_generic_is_fully_reserved(self):
        generic = self.task(
            "/countries", {}, "index", "global", priority=1,
        )
        day = timezone.now().date().isoformat()
        calendar = self.task(
            "/fixtures", {"date": day}, "date", day, priority=15,
        )
        player = self.task(
            "/players", {"id": 563, "season": timezone.now().year},
            "player_season", 563, priority=31,
        )
        floor = share_floor(self.state(), protect_players=False)
        def fake_http(*args, **kwargs):
            import requests
            resp = requests.Response()
            resp.status_code = 200
            resp._content = b'{"errors":[],"response":[]}'
            resp.headers.update({
                "X-RateLimit-Requests-Limit": "75000",
                "X-RateLimit-Requests-Remaining": str(floor),
            })
            return resp
        def check(_):
            with patch("requests.sessions.Session.request",
                       side_effect=AssertionError("No real provider HTTP")):
                result = run(
                    self.provider, max_requests=1, pause_seconds=0,
                    request_fn=fake_http, auto_seed=False,
                )
            self.assertEqual(result["requests"], 1)
            self.assertEqual(result["success"], 1)
            for row in (generic, calendar, player):
                row.refresh_from_db()
            self.assertEqual(generic.status, "pending")
            self.assertEqual(player.status, "pending")
            self.assertEqual(player.attempts, 0)
            # /fixtures?date=today is a recurring 5-minute calendar task:
            # successful HTTP explicitly requeues it as pending, not done.
            self.assertEqual(calendar.status, "pending")
            self.assertEqual(calendar.attempts, 1)
            self.assertGreater(
                calendar.not_before,
                timezone.now() + timedelta(minutes=2),
            )
            self.assertEqual(calendar.last_http_status, 200)
        _, recorded = self.ledger(self.state(left=floor + 1), check)
        self.assertEqual(recorded["used"]["calendar"], 1)
        self.assertEqual(recorded["used"].get("player_career", 0), 0)

    def test_runner_continues_player_after_calendar_cap(self):
        self.task("/countries", {}, "index", "global", priority=1)
        calendar = self.task(
            "/fixtures", {"date": self.day}, "date", self.day, priority=15,
        )
        player = self.task(
            "/players", {"id": 563, "season": timezone.now().year},
            "player_season", 563, priority=31,
        )
        def fake_http(*args, **kwargs):
            import requests
            resp = requests.Response()
            resp.status_code = 200
            resp._content = b'{"errors":[],"response":[]}'
            resp.headers.update({
                "X-RateLimit-Requests-Limit": "75000",
                "X-RateLimit-Requests-Remaining": "70999",
            })
            return resp

        def check(_):
            with patch("requests.sessions.Session.request",
                       side_effect=AssertionError("No real provider HTTP")):
                result = run(
                    self.provider, max_requests=1,
                    pause_seconds=0, request_fn=fake_http, auto_seed=False,
                )
            self.assertEqual(result["requests"], 1)
            calendar.refresh_from_db()
            player.refresh_from_db()
            self.assertEqual(calendar.status, "pending")
            self.assertEqual(calendar.last_error, "CALENDAR_DAILY_BUDGET")
            self.assertEqual(player.status, "done")
        _, final = self.ledger(
            self.state(left=74000, used={"calendar": 1000}), check,
        )
        self.assertEqual(final["used"]["player_career"], 1)
        self.assertEqual(final["used"]["calendar"], 1000)

    def test_paid_fallback_alternates_history_and_exact_seasons_before_team_pages(self):
        # Actual symptom from 20 Oct: thousands of generic team requests,
        # zero /players/teams and zero season-scoped player requests.
        generic = self.task(
            "/countries", {}, "index", "global", priority=-10,
        )
        bulk = self.task(
            "/players", {"team": 33, "season": timezone.now().year},
            "team_season", 33, priority=5,
        )
        membership = self.task(
            "/players/teams", {"player": 563}, "player", 563, priority=30,
        )
        season = self.task(
            "/players", {"id": 563, "season": timezone.now().year - 1},
            "player_season", 563, priority=38,
        )
        floor = share_floor(self.state(), protect_players=False)
        def fake_http(*args, **kwargs):
            import requests
            response = requests.Response()
            response.status_code = 200
            response._content = b'{"errors":[],"response":[]}'
            response.headers.update({
                "X-RateLimit-Requests-Limit": "75000",
                "X-RateLimit-Requests-Remaining": str(floor + 2),
            })
            return response
        def check(_):
            with patch("requests.sessions.Session.request",
                       side_effect=AssertionError("No external provider HTTP")):
                result = run(self.provider, max_requests=2,
                             pause_seconds=0, request_fn=fake_http,
                             auto_seed=False)
            self.assertEqual(result["requests"], 2)
            self.assertEqual(result["success"], 2)
            for task, status in (
                (generic, "pending"),
                (bulk, "pending"),
                (membership, "done"),
                (season, "done"),
            ):
                task.refresh_from_db()
                self.assertEqual(task.status, status)
        _, state = self.ledger(self.state(left=floor + 2), check)
        self.assertEqual(state["used"]["player_career"], 2)
        self.assertEqual(state["used"].get("calendar", 0), 0)

    def test_phase_acquisition_never_treats_team_pages_as_player_history(self):
        from provider_data.archive_runner import _acquire

        generic = self.task(
            "/players", {"team": 33, "season": timezone.now().year},
            "team_season", 33, priority=2,
        )
        discovery = self.task(
            "/players/teams", {"player": 563}, "player", 563, priority=30,
        )
        season = self.task(
            "/players", {"id": 563, "season": timezone.now().year - 2},
            "player_season", 563, priority=38,
        )
        first = _acquire(self.provider, quota_mode="player", career_phase="teams")
        self.assertEqual(first.pk, discovery.pk)
        second = _acquire(self.provider, quota_mode="player", career_phase="season")
        self.assertEqual(second.pk, season.pk)
        generic.refresh_from_db()
        self.assertEqual(generic.status, "pending")

    def test_bulk_phase_can_select_focused_team_season_without_leaking_quota(self):
        from provider_data.archive_runner import _acquire
        bulk = self.task(
            "/players", {"team": 33, "season": timezone.now().year, "page": 2},
            "team_season", 33, priority=28,
        )
        other = self.task(
            "/players", {"team": 99, "season": timezone.now().year, "page": 1},
            "team_season", 99, priority=50,
        )
        exact = self.task(
            "/players", {"id": 563, "season": timezone.now().year},
            "player_season", 563, priority=27,
        )
        selected = _acquire(
            self.provider, quota_mode="player", career_phase="bulk",
        )
        self.assertEqual(selected.pk, bulk.pk)
        self.assertEqual(classify_task(selected), "player")
        for item in (exact, other):
            item.refresh_from_db()
            self.assertEqual(item.status, "pending")

    def test_player_team_memberships_do_not_starve_behind_seasons(self):
        generic = self.task("/countries", {}, "index", "global", priority=-10)
        seasons = self.task("/players/seasons", {"player": 101}, "player", 101, priority=1)
        membership = self.task("/players/teams", {"player": 102}, "player", 102, priority=90)
        detail = self.task("/players", {"id": 102, "season": timezone.now().year - 1},
                           "player_season", 102, priority=5)
        floor = share_floor(self.state(), protect_players=False)

        def fake_http(*args, **kwargs):
            import requests
            response = requests.Response()
            response.status_code = 200
            response._content = b'{"errors":[],"response":[]}'
            response.headers.update({
                "X-RateLimit-Requests-Limit": "75000",
                "X-RateLimit-Requests-Remaining": str(floor + 3),
            })
            return response

        def check(_):
            with patch("requests.sessions.Session.request",
                       side_effect=AssertionError("No provider HTTP")):
                result = run(self.provider, max_requests=3, pause_seconds=0,
                             request_fn=fake_http, auto_seed=False)
            self.assertEqual(result["requests"], 3)
            self.assertEqual(result["success"], 3)
            for task, status in ((generic, "pending"), (seasons, "done"),
                                 (membership, "done"), (detail, "done")):
                task.refresh_from_db()
                self.assertEqual(task.status, status)
            self.assertEqual(membership.attempts, 1)

        _, ledger = self.ledger(self.state(left=floor + 3), check)
        self.assertEqual(ledger["used"]["player_career"], 3)
        self.assertEqual(ledger["used"].get("calendar", 0), 0)

    def test_discovery_subqueues_do_not_mix_seasons_with_memberships(self):
        from provider_data.archive_runner import _acquire
        generic = self.task("/players", {"team": 33, "season": timezone.now().year},
                            "team_season", 33, priority=1)
        seasons = self.task("/players/seasons", {"player": 101}, "player", 101, priority=10)
        membership = self.task("/players/teams", {"player": 102}, "player", 102, priority=99)
        selected = _acquire(self.provider, quota_mode="player", career_phase="teams")
        self.assertEqual(selected.pk, membership.pk)
        selected = _acquire(self.provider, quota_mode="player", career_phase="seasons")
        self.assertEqual(selected.pk, seasons.pk)
        generic.refresh_from_db()
        self.assertEqual(generic.status, "pending")

    def test_focused_squad_task_enters_existing_player_context_lane(self):
        # Same protected player allocation and cadence; squads must not
        # starve behind huge legacy fixture and season backlogs.
        from provider_data.archive_runner import _acquire
        squad = self.task(
            "/players/squads", {"team": 66}, "team", 66, priority=21,
        )
        profile = self.task(
            "/players/profiles", {"player": 563},
            "player", 563, priority=23,
        )
        old = self.task(
            "/players", {"id": 563, "season": 2018},
            "player_season", 563, priority=20,
        )
        chosen = _acquire(
            self.provider, quota_mode="player", career_phase="context",
        )
        self.assertEqual(chosen.pk, squad.pk)
        profile.refresh_from_db()
        old.refresh_from_db()
        self.assertEqual(profile.status, "pending")
        self.assertEqual(old.status, "pending")

    def test_focused_squad_gets_one_existing_all_mode_fairness_turn(self):
        from provider_data.archive_runner import _acquire
        fixture = self.task(
            "/fixtures", {"date": (timezone.now().date() - timedelta(days=1)).isoformat()},
            "date", (timezone.now().date() - timedelta(days=1)).isoformat(),
            priority=20,
        )
        squad = self.task(
            "/players/squads", {"team": 66}, "team", 66, priority=21,
        )
        chosen = _acquire(self.provider, prefer_player_context=True)
        self.assertEqual(chosen.pk, squad.pk)
        fixture.refresh_from_db()
        self.assertEqual(fixture.status, "pending")

    def test_context_lane_selects_only_exact_player_auxiliary_tasks(self):
        from provider_data.archive_runner import _acquire

        bulk = self.task("/players", {"team": 11, "season": timezone.now().year},
                         "team_season", 11, priority=1)
        exact = self.task("/players", {"id": 563, "season": timezone.now().year},
                          "player_season", 563, priority=1)
        profile = self.task("/players/profiles", {"player": 563},
                            "player", 563, priority=34)
        ctx = _acquire(self.provider, quota_mode="player", career_phase="context")
        self.assertEqual(ctx.pk, profile.pk)
        bulk.refresh_from_db()
        exact.refresh_from_db()
        self.assertEqual(bulk.status, "pending")
        self.assertEqual(exact.status, "pending")

    def test_paid_player_reserve_gives_context_and_seasons_both_turns(self):
        # Actual 26 Oct symptom: /players/teams and /players/seasons fully
        # completed for 2000 players, 3515 seasons and 7932 auxiliary jobs
        # remained due. Context must get turns even if season priority wins.
        self.task("/countries", {}, "index", "global", priority=-10)
        season_tasks = [
            self.task("/players", {"id": pid, "season": timezone.now().year},
                      "player_season", pid, priority=31)
            for pid in (563, 564, 565, 566)
        ]
        context_tasks = [
            self.task(path, {"player": 563}, "player", 563, priority=34)
            for path in ("/players/profiles", "/transfers",
                         "/sidelined", "/trophies")
        ]
        floor = share_floor(self.state(), protect_players=False)

        def fake_http(*args, **kwargs):
            import requests
            response = requests.Response()
            response.status_code = 200
            response._content = b'{"errors":[],"response":[]}'
            response.headers.update({
                "X-RateLimit-Requests-Limit": "75000",
                "X-RateLimit-Requests-Remaining": str(floor + 4),
            })
            return response

        def run_four(_):
            with patch("requests.sessions.Session.request",
                       side_effect=AssertionError("No external football HTTP")):
                result = run(
                    self.provider, max_requests=4,
                    pause_seconds=0, request_fn=fake_http, auto_seed=False,
                )
            self.assertEqual(result["requests"], 4)
            seasons_done = 0
            context_done = 0
            for item in season_tasks:
                item.refresh_from_db()
                seasons_done += item.status == "done"
            for item in context_tasks:
                item.refresh_from_db()
                context_done += item.status == "done"
            self.assertEqual(seasons_done, 2)
            self.assertEqual(context_done, 2)

        _, ledger = self.ledger(self.state(left=floor + 4), run_four)
        self.assertEqual(ledger["used"]["player_career"], 4)
        self.assertEqual(ledger["used"].get("match_center", 0), 0)

    def test_all_mode_context_does_not_preempt_live_or_calendar(self):
        from provider_data.archive_runner import _acquire

        live = self.task("/fixtures", {"live": "all"}, "date", self.day,
                         priority=0)
        calendar = self.task("/fixtures", {"date": self.day},
                             "date", self.day, priority=6)
        season = self.task("/players", {"id": 563, "season": timezone.now().year},
                           "player_season", 563, priority=31)
        context = self.task("/players/profiles", {"player": 563},
                            "player", 563, priority=34)
        acquired = [
            _acquire(self.provider, prefer_player_context=True)
            for _ in range(4)
        ]
        self.assertEqual(
            [row.pk for row in acquired],
            [live.pk, calendar.pk, context.pk, season.pk],
        )
        self.assertTrue(all(row.status == "running" for row in acquired))

    def test_normal_paid_all_mode_gives_context_one_of_four_season_slots(self):
        # The player-only protected fallback alone cannot fix starvation:
        # with sufficient verified API headroom the archive runs in "all"
        # mode and priority-31 /players beats priority-34 context forever.
        seasons = [
            self.task("/players", {"id": pid, "season": timezone.now().year},
                      "player_season", pid, priority=31)
            for pid in (563, 564, 565, 566)
        ]
        auxiliary = [
            self.task(ep, {"player": 563}, "player", 563, priority=34)
            for ep in (
                "/players/profiles", "/transfers",
                "/sidelined", "/trophies",
            )
        ]

        def fake_http(*args, **kwargs):
            import requests
            resp = requests.Response()
            resp.status_code = 200
            resp._content = b'{"errors":[],"response":[]}'
            resp.headers.update({
                "X-RateLimit-Requests-Limit": "75000",
                "X-RateLimit-Requests-Remaining": "74900",
            })
            return resp

        def check(_):
            with patch("requests.sessions.Session.request",
                       side_effect=AssertionError("No provider HTTP")):
                result = run(
                    self.provider, max_requests=4,
                    pause_seconds=0, request_fn=fake_http,
                    auto_seed=False,
                )
            self.assertEqual(result["requests"], 4)
            self.assertEqual(result["success"], 4)
            for task in seasons + auxiliary:
                task.refresh_from_db()
            self.assertEqual(sum(x.status == "done" for x in seasons), 3)
            self.assertEqual(sum(x.status == "done" for x in auxiliary), 1)

        _, ledger = self.ledger(self.state(left=75000), check)
        self.assertEqual(ledger["used"]["player_career"], 4)
        self.assertEqual(ledger["used"].get("match_center", 0), 0)
        self.assertEqual(ledger["used"].get("calendar", 0), 0)

    def test_recent_fixture_backlog_cannot_starve_native_player_data(self):
        # Production symptom: 92 /fixtures receipts in 14 minutes after a
        # verified 30k player-headroom recovery, zero player observations.
        # Yesterday's listing (P21) used to beat all season (P48) and
        # context (P34) requests while all-mode quota had remaining room.
        today = timezone.now().date()
        yesterday = (today - timedelta(days=1)).isoformat()
        prev_day = (today - timedelta(days=2)).isoformat()
        fixture_rows = [
            self.task("/fixtures", {"date": day}, "date", day, priority=prio)
            for day, prio in ((yesterday, 21), (prev_day, 22))
        ]
        season = self.task(
            "/players", {"id": 563, "season": today.year},
            "player_season", 563, priority=48,
        )
        profile = self.task(
            "/players/profiles", {"player": 563},
            "player", 563, priority=34,
        )

        def fake_http(*args, **kwargs):
            import requests
            resp = requests.Response()
            resp.status_code = 200
            resp._content = b'{"errors":[],"response":[]}'
            resp.headers.update({
                "X-RateLimit-Requests-Limit": "75000",
                "X-RateLimit-Requests-Remaining": "74900",
            })
            return resp

        def check(_):
            with patch.dict(os.environ, {
                "MAGICSCORE_ARCHIVE_CURRENT_ONLY": "1",
            }), patch("requests.sessions.Session.request",
                     side_effect=AssertionError("No provider HTTP")):
                result = run(
                    self.provider, max_requests=4,
                    pause_seconds=0, request_fn=fake_http,
                    auto_seed=False,
                )
            self.assertEqual(result["requests"], 4)
            self.assertEqual(result["success"], 4)
            for task in fixture_rows + [season, profile]:
                task.refresh_from_db()
                self.assertEqual(task.status, "done")

        _, ledger = self.ledger(self.state(), check)
        self.assertEqual(ledger["used"]["player_career"], 2)
        self.assertEqual(ledger["used"]["calendar"], 2)
        self.assertEqual(ledger["used"].get("match_center", 0), 0)

    def test_protected_calendar_fallback_interleaves_players_with_calendar(self):
        # Actual 26 Oct: paid ledger fell to normal all-mode floor, so the
        # runner stayed in "calendar" fallback. 92 fixture HTTP responses
        # accumulated, while player_career remained unchanged. This must
        # give two player turns even with six more calendar jobs waiting.
        today = timezone.now().date()
        generic = self.task(
            "/countries", {}, "index", "global", priority=-10,
        )
        calendar = [
            self.task(
                "/fixtures", {"league": 100 + i, "season": today.year},
                "league_season", 100 + i, priority=21,
            )
            for i in range(6)
        ]
        season = self.task(
            "/players", {"id": 563, "season": today.year},
            "player_season", 563, priority=48,
        )
        profile = self.task(
            "/players/profiles", {"player": 563},
            "player", 563, priority=34,
        )

        used = {
            "player_career": 25883, "full_archive": 25883,
            "match_center": 1873, "odds": 360,
        }
        initial = self.state(used=used)
        left = share_floor(initial) - 100
        self.assertGreater(
            left, share_floor(initial, protect_players=False) + 4,
        )

        def fake_http(*args, **kwargs):
            import requests
            resp = requests.Response()
            resp.status_code = 200
            resp._content = b'{"errors":[],"response":[]}'
            resp.headers.update({
                "X-RateLimit-Requests-Limit": "75000",
                "X-RateLimit-Requests-Remaining": str(left - 10),
            })
            return resp

        def check(_):
            with patch.dict(os.environ, {
                "MAGICSCORE_ARCHIVE_CURRENT_ONLY": "1",
            }), patch("requests.sessions.Session.request",
                     side_effect=AssertionError("No provider HTTP")):
                result = run(
                    self.provider, max_requests=4,
                    pause_seconds=0, request_fn=fake_http,
                    auto_seed=False,
                )
            self.assertEqual(result["requests"], 4)
            self.assertEqual(result["success"], 4)
            generic.refresh_from_db()
            self.assertEqual(generic.status, "pending")
            for row in calendar + [season, profile]:
                row.refresh_from_db()
            self.assertEqual(sum(row.status == "done" for row in calendar), 2)
            self.assertEqual(season.status, "done")
            self.assertEqual(profile.status, "done")

        _, ledger = self.ledger(self.state(left=left, used=used), check)
        self.assertEqual(ledger["used"]["player_career"], 25885)
        self.assertEqual(ledger["used"]["calendar"], 2)
        self.assertEqual(ledger["used"]["match_center"], 1873)

    def test_live_and_current_fixture_wins_over_background_player_fairness(self):
        from provider_data.archive_runner import _acquire

        today = timezone.now().date()
        yesterday = (today - timedelta(days=1)).isoformat()
        live = self.task(
            "/fixtures", {"live": "all"}, "live", "global", priority=-20,
        )
        current = self.task(
            "/fixtures", {"date": today.isoformat()}, "date",
            today.isoformat(), priority=6,
        )
        old = self.task(
            "/fixtures", {"date": yesterday}, "date",
            yesterday, priority=21,
        )
        context = self.task(
            "/transfers", {"player": 563}, "player", 563, priority=34,
        )
        season = self.task(
            "/players", {"id": 563, "season": today.year},
            "player_season", 563, priority=48,
        )
        picked = [
            _acquire(
                self.provider, prefer_player_context=True,
                prefer_player_season=True,
            ),
            _acquire(
                self.provider, prefer_player_context=True,
                prefer_player_season=True,
            ),
            _acquire(self.provider, prefer_player_context=True),
            _acquire(self.provider, prefer_player_season=True),
            _acquire(self.provider),
        ]
        self.assertEqual(
            [row.pk for row in picked],
            [live.pk, current.pk, context.pk, season.pk, old.pk],
        )

    def test_header_anomaly_and_provider_floor_still_block_everything(self):
        player = self.task(
            "/players/teams", {"player": 563}, "player", 563,
        )
        state = self.state(left=74000)
        state["quota_header_hold"] = {
            "day": self.day, "reason": "unexplained_drop_over_250",
        }
        def check(_):
            self.assertEqual(debit(player), (False, "PROVIDER_HEADER_HOLD"))
        _, recorded = self.ledger(state, check)
        self.assertNotIn("player_career", recorded["used"])
