"""No HTTP, shared-quota-safe targeted corner/yellow archive queue tests."""
from datetime import timedelta
from io import StringIO
import json
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from football.models import (
    ExternalMatchId, ExternalTournamentId, Match, Season, Team, Tournament,
)
from provider_data.archive_models import ProviderArchiveTask
from provider_data.archive_plan import task_key
from provider_data.models import Provider
from predictions.management.commands.prioritize_set_piece_history import (
    ARCHIVE_PRIORITY, planned_missing_stat_tasks,
)


class PrioritizeProSetPieceHistoryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.provider = Provider.objects.create(
            slug="api_football", name="API Football",
        )
        cls.tournament = Tournament.objects.create(name="Test Premier")
        cls.other_tournament = Tournament.objects.create(name="Other")
        ExternalTournamentId.objects.create(
            provider="api_football", tournament=cls.tournament,
            external_id="39",
        )
        ExternalTournamentId.objects.create(
            provider="api_football", tournament=cls.other_tournament,
            external_id="90000",
        )
        cls.season = Season.objects.create(
            tournament=cls.tournament, name="2026",
        )
        cls.other_season = Season.objects.create(
            tournament=cls.other_tournament, name="2026",
        )
        cls.home = Team.objects.create(name="H")
        cls.away = Team.objects.create(name="A")
        cls.matches = []
        for i in range(4):
            match = Match.objects.create(
                tournament=cls.tournament, season=cls.season,
                home_team=cls.home, away_team=cls.away,
                start_timestamp=timezone.now() - timedelta(days=10 + i),
                home_score=2, away_score=1, status="FT",
            )
            ExternalMatchId.objects.create(
                match=match, provider="api_football",
                external_id=str(100000 + i),
            )
            cls.matches.append(match)
        incomplete = Match.objects.create(
            tournament=cls.tournament, season=cls.season,
            home_team=cls.home, away_team=cls.away,
            start_timestamp=timezone.now() - timedelta(days=6),
            home_score=None, away_score=None, status="NS",
        )
        ExternalMatchId.objects.create(
            match=incomplete, provider="api_football", external_id="100099",
        )
        other = Match.objects.create(
            tournament=cls.other_tournament, season=cls.other_season,
            home_team=cls.home, away_team=cls.away,
            start_timestamp=timezone.now() - timedelta(days=7),
            home_score=1, away_score=0, status="FT",
        )
        ExternalMatchId.objects.create(
            match=other, provider="api_football", external_id="100098",
        )

    def run_command(self, *, apply=False, limit=3):
        out = StringIO()
        with patch("requests.sessions.Session.request",
                   side_effect=AssertionError("HTTP forbidden")):
            call_command(
                "prioritize_set_piece_history", max_tasks=limit,
                max_candidates=30, apply=apply, stdout=out,
            )
        return json.loads(out.getvalue())

    def test_dry_run_apply_idempotency_and_unchanged_other_leagues(self):
        first = self.run_command(limit=3)
        self.assertEqual(first["tasks"]["planned"], 3)
        self.assertEqual(first["tasks"]["new_task_candidates"], 3)
        self.assertEqual(first["provider_http"], 0)
        self.assertEqual(first["quota_debited"], 0)
        self.assertEqual(ProviderArchiveTask.objects.count(), 0)

        applied = self.run_command(apply=True, limit=3)
        self.assertEqual(applied["tasks"]["created"], 3)
        tasks = list(ProviderArchiveTask.objects.all())
        self.assertEqual(len(tasks), 3)
        self.assertTrue(all(t.endpoint == "/fixtures/statistics" for t in tasks))
        self.assertTrue(all(t.priority == ARCHIVE_PRIORITY for t in tasks))
        self.assertTrue(all(t.resource_kind == "fixture" for t in tasks))
        self.assertTrue(all(t.status == "pending" for t in tasks))
        self.assertTrue(all(t.params["fixture"] < 100004 for t in tasks))

        # The next invocation must advance to the next missing fixture,
        # not waste the first three slots on tasks created previously.
        second = self.run_command(apply=True, limit=3)
        self.assertEqual(second["tasks"].get("created", 0), 1)
        self.assertEqual(ProviderArchiveTask.objects.count(), 4)
        third = self.run_command(apply=True, limit=3)
        self.assertEqual(third["tasks"].get("created", 0), 0)
        self.assertEqual(ProviderArchiveTask.objects.count(), 4)

    def test_does_not_restart_completed_archive_tasks(self):
        newest = max(self.matches, key=lambda m: m.start_timestamp)
        native = ExternalMatchId.objects.get(match=newest).external_id
        done = ProviderArchiveTask.objects.create(
            provider=self.provider,
            request_hash=task_key(
                "/fixtures/statistics", {"fixture": int(native)}
            ),
            endpoint="/fixtures/statistics",
            params={"fixture": int(native)},
            priority=50, status="done",
            resource_kind="fixture", resource_id=native,
        )
        outcome = self.run_command(apply=True, limit=1)
        self.assertEqual(outcome["coverage"]["skipped_done_blocked_or_running"], 1)
        self.assertEqual(outcome["tasks"]["created"], 1)
        done.refresh_from_db()
        self.assertEqual(done.status, "done")
        self.assertEqual(done.priority, 50)
        self.assertEqual(ProviderArchiveTask.objects.count(), 2)

    def test_existing_pending_task_promoted_without_duplicate(self):
        newest = max(self.matches, key=lambda m: m.start_timestamp)
        native = ExternalMatchId.objects.get(match=newest).external_id
        pending = ProviderArchiveTask.objects.create(
            provider=self.provider,
            request_hash=task_key(
                "/fixtures/statistics", {"fixture": int(native)}
            ),
            endpoint="/fixtures/statistics",
            params={"fixture": int(native)},
            priority=50, status="pending",
            resource_kind="fixture", resource_id=native,
        )
        outcome = self.run_command(apply=True, limit=1)
        self.assertEqual(outcome["tasks"]["promoted"], 1)
        pending.refresh_from_db()
        self.assertEqual(pending.priority, ARCHIVE_PRIORITY)

    def test_cap_fills_actionable_jobs_after_existing_completed_jobs(self):
        for fixture in self.matches[:3]:
            native = ExternalMatchId.objects.get(match=fixture).external_id
            ProviderArchiveTask.objects.create(
                provider=self.provider,
                request_hash=task_key(
                    "/fixtures/statistics", {"fixture": int(native)}
                ),
                endpoint="/fixtures/statistics",
                params={"fixture": int(native)}, priority=50,
                status="done", resource_kind="fixture", resource_id=native,
            )
        dry = self.run_command(limit=1)
        self.assertEqual(dry["tasks"]["planned"], 1)
        self.assertEqual(dry["coverage"]["skipped_done_blocked_or_running"], 3)
        self.assertEqual(dry["tasks"]["new_task_candidates"], 1)
        outcome = self.run_command(apply=True, limit=1)
        self.assertEqual(outcome["tasks"]["created"], 1)
        self.assertEqual(ProviderArchiveTask.objects.count(), 4)

    def test_current_only_keeps_only_targeted_verified_old_fixture(self):
        import os
        from provider_data.archive_runner import _acquire
        newest = max(self.matches, key=lambda m: m.start_timestamp)
        native = ExternalMatchId.objects.get(match=newest).external_id
        targeted = ProviderArchiveTask.objects.create(
            provider=self.provider,
            request_hash=task_key(
                "/fixtures/statistics", {"fixture": int(native)},
            ),
            endpoint="/fixtures/statistics",
            params={"fixture": int(native)},
            priority=ARCHIVE_PRIORITY, status="pending",
            resource_kind="fixture", resource_id=native,
        )
        ProviderArchiveTask.objects.create(
            provider=self.provider,
            request_hash=task_key(
                "/fixtures/statistics", {"fixture": 989898},
            ),
            endpoint="/fixtures/statistics",
            params={"fixture": 989898},
            priority=1, status="pending",
            resource_kind="fixture", resource_id="989898",
        )
        with patch.dict(os.environ, {"MAGICSCORE_ARCHIVE_CURRENT_ONLY": "1"}):
            actual = _acquire(self.provider, quota_mode="all")
        self.assertIsNotNone(actual)
        self.assertEqual(actual.pk, targeted.pk)
        actual.refresh_from_db()
        self.assertEqual(actual.status, "running")

    def test_fixtures_need_exact_native_ids_and_correct_status(self):
        planned, counts = planned_missing_stat_tasks(
            max_candidates=30, max_tasks=20,
        )
        self.assertEqual(counts["cohort"], 4)
        self.assertEqual(len(planned), 4)
        self.assertEqual(
            {row["native_fixture"] for row in planned},
            {"100000", "100001", "100002", "100003"},
        )
