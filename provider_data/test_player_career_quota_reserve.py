"""Verified 75k quota: protect LIVE + give Player Center real HTTP allowance.

All tests use local temporary ledgers and injected fake HTTP. No provider spend.
"""
import json
import os
from datetime import date, timedelta, timezone as utc
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone

from data_collector.api_football.quota import (
    DailyQuota, QuotaPaused, PLAYER_CAREER_DAILY_RESERVE,
    paid_shared_floor,
)
from provider_data.archive_budget import (
    _is_player_career, _shared_match_center_floor, debit,
)
from provider_data.archive_models import ProviderArchiveTask
from provider_data.archive_plan import enqueue
from provider_data.archive_runner import run
from provider_data.models import Provider


class PaidPlayerCareerQuotaTests(TestCase):
    def setUp(self):
        self.provider = Provider.objects.create(
            slug="api_football", name="API-Football",
        )
        self.day = timezone.now().astimezone(utc.utc).date().isoformat()
        # Tests exercise the paid algorithm irrespective of today's rollout
        # date. Production activates no earlier than 2026-10-19 UTC.
        self.rollout = patch(
            "data_collector.api_football.quota.PLAYER_CAREER_START_DAY",
            date.fromisoformat(self.day),
        )
        self.rollout.start()
        self.addCleanup(self.rollout.stop)

    def state(self, *, remaining=40000, used=None, verified=True):
        state = {"day": self.day, "remaining": remaining, "used": used or {}}
        if verified:
            state.update(
                confirmed_api_limit=75000,
                quota_status_baselined_day=self.day,
            )
        return state

    def run_with_ledger(self, state, fn):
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

    def task(self, endpoint, params, kind, rid, priority=40):
        enqueue(self.provider, endpoint, params, priority=priority,
                kind=kind, resource_id=str(rid))
        return ProviderArchiveTask.objects.get(
            provider=self.provider, endpoint=endpoint, params=params,
        )

    def test_rollout_does_not_reprice_2026_10_18_midday_live(self):
        with patch(
            "data_collector.api_football.quota.PLAYER_CAREER_START_DAY",
            date(2026, 10, 19),
        ):
            earlier = {
                "day": "2026-10-18", "remaining": 8289,
                "confirmed_api_limit": 75000,
                "quota_status_baselined_day": "2026-10-18",
                "used": {"match_center": 1234},
            }
            self.assertIsNone(paid_shared_floor(
                earlier, include_player_career=True,
            ))

    def test_paid_consumers_protect_career_and_all_other_shares(self):
        budget = PLAYER_CAREER_DAILY_RESERVE
        self.assertEqual(budget, 1500)
        base = self.state()
        full_floor = paid_shared_floor(
            base, include_player_career=True,
        )
        self.assertEqual(full_floor - _shared_match_center_floor(base), budget)
        other_floor = paid_shared_floor(
            base, exempt="odds", include_player_career=True,
        )
        self.assertGreater(other_floor, 10000)

        def check(path):
            quota = DailyQuota(path, "odds", {"odds": 600})
            try:
                quota.charge(0)
            except QuotaPaused as exc:
                self.assertEqual(exc.reason, "daily_reserve")
            else:
                self.fail("Ordinary consumer consumed protected career budget")
            with quota.state() as state:
                self.assertNotIn("odds", state["used"])
                state["remaining"] = other_floor + 1
            day, left = quota.charge(0)
            self.assertEqual(day, self.day)
            self.assertEqual(left, other_floor)

        _, recorded = self.run_with_ledger(
            self.state(remaining=other_floor), check,
        )
        self.assertEqual(recorded["used"]["odds"], 1)

    def test_career_task_spends_last_reserved_slot_without_taking_live(self):
        player = self.task(
            "/players", {"id": 563, "season": timezone.now().year},
            "player_season", "563",
        )
        generic = self.task("/countries", {}, "index", "global")
        remaining_used = {"player_career": 1499}
        base_floor = _shared_match_center_floor(
            self.state(used=remaining_used),
        )

        def check(_):
            self.assertFalse(_is_player_career(generic))
            self.assertTrue(_is_player_career(player))
            self.assertEqual(
                debit(generic), (False, "PLAYER_CAREER_RESERVE"),
            )
            self.assertEqual(debit(player), (True, "OK"))
            self.assertEqual(
                debit(player), (False, "MATCH_CENTER_RESERVE"),
            )

        _, recorded = self.run_with_ledger(
            self.state(remaining=base_floor + 1, used=remaining_used),
            check,
        )
        self.assertEqual(recorded["remaining"], base_floor)
        self.assertEqual(recorded["used"]["player_career"], 1500)
        self.assertEqual(recorded["used"]["full_archive"], 1)

    def test_career_cannot_borrow_live_or_misidentify_other_players(self):
        legitimate = self.task(
            "/players/teams", {"player": 563}, "player", "563",
        )
        mismatched = self.task(
            "/transfers", {"player": 999}, "player", "563",
        )
        # Exactly a player request, but resource owner ID does NOT match.
        self.assertTrue(_is_player_career(legitimate))
        self.assertFalse(_is_player_career(mismatched))
        due = self.state()
        base_floor = _shared_match_center_floor(due)

        def check(_):
            self.assertEqual(
                debit(legitimate), (False, "MATCH_CENTER_RESERVE"),
            )
            self.assertEqual(
                debit(mismatched), (False, "MATCH_CENTER_RESERVE"),
            )

        _, recorded = self.run_with_ledger(
            self.state(remaining=base_floor), check,
        )
        self.assertNotIn("player_career", recorded["used"])

    def test_unverified_paid_upgrade_never_unlocks_career_share(self):
        player = self.task(
            "/players", {"id": 563, "season": timezone.now().year},
            "player_season", "563",
        )
        self.assertIsNone(paid_shared_floor(self.state(verified=False)))
        yesterday = (timezone.now() - timedelta(days=1)).date().isoformat()
        stale = self.state()
        stale["quota_status_baselined_day"] = yesterday

        def check(path):
            self.assertEqual(
                debit(player), (False, "PROVIDER_TIER_UNVERIFIED"),
            )
            quota = DailyQuota(path, "odds", {"odds": 600})
            with self.assertRaises(QuotaPaused) as error:
                quota.charge(0)
            self.assertEqual(error.exception.reason,
                             "provider_tier_unverified")

        _, recorded = self.run_with_ledger(stale, check)
        self.assertNotIn("player_career", recorded["used"])

    def test_runner_switches_to_career_when_generic_budget_is_reserved(self):
        generic = self.task("/countries", {}, "index", "global", priority=1)
        player = self.task(
            "/players", {"id": 563, "season": timezone.now().year},
            "player_season", "563", priority=31,
        )
        base_floor = _shared_match_center_floor(self.state())
        headers = {
            "x-ratelimit-requests-limit": "75000",
            "x-ratelimit-requests-remaining": str(base_floor),
        }

        def fake_request(*args, **kwargs):
            import requests
            resp = requests.Response()
            resp.status_code = 200
            resp._content = b'{"response":[],"errors":[]}'
            resp.headers.update(headers)
            return resp

        def check(_):
            with patch("requests.sessions.Session.request",
                       side_effect=AssertionError("Real HTTP forbidden")):
                # The archive runner uses only injected synthetic transport.
                result = run(
                    self.provider, max_requests=1, pause_seconds=0,
                    request_fn=fake_request, auto_seed=False,
                )
            self.assertEqual(result["requests"], 1)
            self.assertEqual(result["success"], 1)
            generic.refresh_from_db()
            player.refresh_from_db()
            self.assertEqual(generic.status, "pending")
            self.assertEqual(generic.last_error, "PLAYER_CAREER_RESERVE")
            self.assertEqual(player.status, "done")

        _, recorded = self.run_with_ledger(
            self.state(remaining=base_floor + 1), check,
        )
        self.assertEqual(recorded["used"]["player_career"], 1)
        self.assertEqual(recorded["used"]["full_archive"], 1)
