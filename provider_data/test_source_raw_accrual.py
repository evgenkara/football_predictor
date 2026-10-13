"""Quota and source selection regression; no HTTP in the test suite."""
from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from football.models import Match, Season, Team, Tournament
from provider_data.management.commands.collect_source_raw_gaps import (
    GOAL_TYPES, goal_can_poll, goal_candidate, goal_inventory_candidate,
)
from provider_data.models import (
    Provider, ProviderFetchRun, ProviderMatchLink, ProviderRawSnapshot,
)


class SourceRawAccrualTests(TestCase):
    def setUp(self):
        self.now = timezone.now()
        tournament = Tournament.objects.create(name="Source RAW Test")
        season = Season.objects.create(tournament=tournament, name="2026")
        home = Team.objects.create(name="Home Testing")
        away = Team.objects.create(name="Away Testing")
        self.match = Match.objects.create(
            home_team=home, away_team=away,
            tournament=tournament, season=season,
            status="finished", home_score=2, away_score=0,
            start_timestamp=self.now - timedelta(hours=5),
        )
        self.goal = Provider.objects.create(
            slug="goal_api", name="GOAL", is_enabled=True,
            base_url="https://goal.example.invalid"
        )
        self.link = ProviderMatchLink.objects.create(
            provider=self.goal, match=self.match,
            external_match_id="native-101",
            source_kickoff=self.match.start_timestamp,
            is_safe=True, is_verified=False,
        )

    def _page(self, day, offset, has_more, *, fetched_at=None):
        return ProviderRawSnapshot.objects.create(
            provider=self.goal, endpoint=f"/fixtures/date/{day}",
            request_key=f"date:{day}:offset:{offset}",
            request_params={"limit": 100, "offset": offset},
            capability="fixtures", semantic_status="success",
            fetched_at=fetched_at or self.now,
            payload={"pagination": {"hasMore": has_more},
                     "data": [{"id": 1, "all_other_keys": {"raw": "retained"}}]},
        )

    def test_goal_inventory_starts_today_when_no_details_available(self):
        self.link.is_safe = False
        self.link.save(update_fields=["is_safe"])
        self.assertEqual(
            goal_inventory_candidate(self.goal, self.now),
            (self.now.date().isoformat(), 0),
        )

    def test_goal_inventory_pages_once_and_then_rotates_dates(self):
        today = self.now.date().isoformat()
        tomorrow = (self.now + timedelta(days=1)).date().isoformat()
        yesterday = (self.now - timedelta(days=1)).date().isoformat()
        self._page(today, 0, True)
        self.assertEqual(goal_inventory_candidate(self.goal, self.now),
                         (today, 100))
        self._page(today, 100, False)
        self.assertEqual(goal_inventory_candidate(self.goal, self.now),
                         (tomorrow, 0))
        self._page(tomorrow, 0, False)
        self.assertEqual(goal_inventory_candidate(self.goal, self.now),
                         (yesterday, 0))
        self._page(yesterday, 0, False)
        self.assertIsNone(goal_inventory_candidate(self.goal, self.now))
        self.assertEqual(
            goal_inventory_candidate(self.goal, self.now + timedelta(hours=7)),
            ((self.now + timedelta(hours=7)).date().isoformat(), 0),
        )

    def test_source_raw_can_collect_inventory_with_no_safe_detail(self):
        self.link.is_safe = False
        self.link.save(update_fields=["is_safe"])
        with patch(
            "provider_data.management.commands.collect_source_raw_gaps.call_command"
        ) as command:
            stream = StringIO()
            call_command("collect_source_raw_gaps", apply=True, stdout=stream)
        command.assert_called_once()
        name, = command.call_args.args
        self.assertEqual(name, "collect_goal_api")
        self.assertEqual(command.call_args.kwargs["max_pages"], 1)
        self.assertEqual(command.call_args.kwargs["start_offset"], 0)
        self.assertIn("goal_inventory_collector_executed", stream.getvalue())

    def test_goal_inventory_global_quota_includes_fixture_pages(self):
        ProviderFetchRun.objects.create(
            provider=self.goal, capability="fixtures",
            scope_key="date:2026-10-13",
            request_count=24, started_at=self.now,
        )
        self.assertEqual(goal_can_poll(self.goal, self.now),
                         (False, "accrual_cap"))

    def test_goal_legacy_cli_keeps_zero_offset_default(self):
        from provider_data.management.commands.collect_goal_api import Command
        parser = Command().create_parser("manage.py", "collect_goal_api")
        opt = parser.parse_args(["--date", "2026-10-13", "--max-pages", "1"])
        self.assertEqual(opt.start_offset, 0)
        advanced = parser.parse_args([
            "--date", "2026-10-13", "--max-pages", "1",
            "--start-offset", "100",
        ])
        self.assertEqual(advanced.start_offset, 100)

    def test_missing_first_goal_steps_through_all_five_raw_endpoints(self):
        for i, kind in enumerate(GOAL_TYPES):
            self.assertEqual(
                goal_candidate(self.goal, self.now),
                ("native-101", kind),
            )
            ProviderRawSnapshot.objects.create(
                provider=self.goal, external_match_id="native-101",
                endpoint=f"/fixtures/native-101/{kind}",
                capability=(
                    "lineups" if kind == "lineups"
                    else "team_match_stats"
                ),
                semantic_status="empty",
                payload={"unmodified_original": ["every", "field"]},
            )
        self.assertIsNone(goal_candidate(self.goal, self.now))

    def test_missing_first_rejects_untrusted_or_misaligned_matches(self):
        self.link.is_safe = False
        self.link.save(update_fields=["is_safe"])
        self.assertIsNone(goal_candidate(self.goal, self.now))
        self.link.is_safe = True
        self.link.source_kickoff += timedelta(minutes=10)
        self.link.save(update_fields=["source_kickoff", "is_safe"])
        self.assertIsNone(goal_candidate(self.goal, self.now))

    def test_global_and_local_goal_daily_caps_and_blocking(self):
        self.assertEqual(goal_can_poll(self.goal, self.now), (True, "ready"))
        ProviderFetchRun.objects.create(
            provider=self.goal, capability="team_match_stats",
            scope_key="details:exact:native-90",
            request_count=25, started_at=self.now,
        )
        self.assertEqual(
            goal_can_poll(self.goal, self.now),
            (False, "accrual_cap"),
        )
        ProviderFetchRun.objects.all().delete()
        ProviderFetchRun.objects.create(
            provider=self.goal, capability="fixtures",
            scope_key="legacy_goal_cycle",
            request_count=550, started_at=self.now,
        )
        self.assertEqual(
            goal_can_poll(self.goal, self.now),
            (False, "global_quota_reserve"),
        )
        ProviderFetchRun.objects.all().delete()
        ProviderRawSnapshot.objects.create(
            provider=self.goal, capability="fixtures",
            semantic_status="rate_limited", fetched_at=self.now,
            payload={"source": "rate_limit"},
        )
        self.assertEqual(
            goal_can_poll(self.goal, self.now),
            (False, "blocked_response"),
        )
        self.goal.is_enabled = False
        self.assertEqual(
            goal_can_poll(self.goal, self.now),
            (False, "disabled"),
        )

    def test_default_preview_is_network_free(self):
        with patch(
            "provider_data.management.commands.collect_source_raw_gaps.call_command"
        ) as command:
            stream = StringIO()
            call_command("collect_source_raw_gaps", stdout=stream)
        command.assert_not_called()
        self.assertIn("goal_eligible", stream.getvalue())
        self.assertFalse(ProviderFetchRun.objects.exists())

    def test_apply_calls_existing_goal_collector_with_one_exact_endpoint(self):
        with patch(
            "provider_data.management.commands.collect_source_raw_gaps.call_command"
        ) as command:
            stream = StringIO()
            call_command("collect_source_raw_gaps", apply=True, stdout=stream)
        command.assert_called_once()
        name, = command.call_args.args
        self.assertEqual(name, "collect_goal_api_details")
        opts = command.call_args.kwargs
        self.assertEqual(opts["external_id"], "native-101")
        self.assertEqual(opts["endpoint"], ["statistics"])
        self.assertEqual(opts["limit"], 1)
        self.assertIn("goal_collector_executed", stream.getvalue())

    def test_existing_goal_collector_accepts_exact_id_mode(self):
        from provider_data.management.commands.collect_goal_api_details import (
            Command,
        )
        parser = Command().create_parser("manage.py", "collect_goal_api_details")
        options = parser.parse_args([
            "--external-id", "native-101",
            "--endpoint", "statistics",
            "--limit", "1",
        ])
        self.assertEqual(options.external_id, "native-101")
        self.assertEqual(options.endpoint, ["statistics"])

    def test_already_running_source_queue_exits_cleanly(self):
        self.goal.is_enabled = False
        self.goal.save(update_fields=["is_enabled"])
        stream = StringIO()
        with patch.dict("os.environ", {"MAGICSCORE_PROMIEDOS_LIVE_ENABLED": "0"}):
            call_command("collect_source_raw_gaps", apply=True, stdout=stream)
        self.assertIn("promiedos_permission_gate", stream.getvalue())
        self.assertIn("saudi_disabled", stream.getvalue())
        self.assertFalse(ProviderFetchRun.objects.exists())
