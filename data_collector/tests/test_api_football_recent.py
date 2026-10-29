import os
import json
from datetime import datetime, timezone
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from data_collector.api_football.client import (
    ApiFootballClient,
)
from football.models import (
    ExternalMatchId,
    ExternalTeamId,
    Match,
    RawMatchData,
    Season,
    Team,
    Tournament,
)


class FakeResponse:

    status_code = 200
    text = ""

    def __init__(
        self,
        data,
        daily_remaining,
        status_code=200,
    ):
        self._data = data
        self.status_code = status_code
        self.headers = {
            "x-ratelimit-requests-remaining": (
                str(daily_remaining)
            ),
        }

    def json(self):
        return self._data


def empty_fixtures():
    return {
        "paging": {
            "current": 1,
            "total": 1,
        },
        "response": [],
    }


def finished_fixture():
    return {
        "fixture": {
            "id": 12345,
            "date": "2026-09-03T18:00:00+00:00",
            "status": {
                "short": "FT",
            },
        },
        "league": {
            "id": 39,
            "name": "Premier League",
            "season": 2026,
        },
        "teams": {
            "home": {
                "id": 1,
                "name": "Home",
            },
            "away": {
                "id": 2,
                "name": "Away",
            },
        },
        "goals": {
            "home": 2,
            "away": 1,
        },
        "events": [],
        "lineups": [],
        "statistics": [],
        "players": [],
    }


def scheduled_fixture(fixture_id, home_id, away_id):
    row = finished_fixture()
    row["fixture"] = {
        "id": fixture_id,
        "date": "2026-12-03T18:00:00+00:00",
        "status": {"short": "NS"},
    }
    row["teams"] = {
        "home": {"id": home_id, "name": f"Home {home_id}"},
        "away": {"id": away_id, "name": f"Away {away_id}"},
    }
    row["goals"] = {"home": None, "away": None}
    return row


class RecentSyncQuotaRegressionTests(TestCase):
    def setUp(self):
        super().setUp()
        # These mocked requests must not debit, or be blocked by, the
        # workstation's live API-Football daily quota ledger. Production
        # quota arbitration remains enabled and unchanged.
        isolated_environment = patch.dict(
            os.environ,
            {
                "API_FOOTBALL_QUOTA_LEDGER": "",
                "MAGICSCORE_P36_MAIN_HTTP_ARCHIVE": "0",
                "MAGICSCORE_P36_HTTP_OBSERVER": "0",
            },
        )
        isolated_environment.start()
        self.addCleanup(isolated_environment.stop)

    def test_mock_client_is_not_bound_to_live_quota_ledger(self):
        client = self.make_client()
        self.assertIsNone(client.quota)
        self.assertIsNone(client.daily_remaining)

    def make_client(
        self,
        responses=(),
        daily_remaining=None,
        max_retries=0,
    ):
        temporary_directory = TemporaryDirectory()
        self.addCleanup(temporary_directory.cleanup)

        client = ApiFootballClient(
            api_key="test-key",
            cache_dir=temporary_directory.name,
            min_request_interval=0,
            max_retries=max_retries,
        )
        client.daily_remaining = daily_remaining
        client.session.get = Mock(
            side_effect=list(responses)
        )
        return client

    def run_recent(self, client, **options):
        stdout = StringIO()
        arguments = {
            "days_back": 0,
            "days_forward": 0,
            "max_requests": 400,
            "request_interval": 0,
            "stdout": stdout,
        }
        arguments.update(options)

        with patch(
            "data_collector.api_football.global_collector."
            "ApiFootballClient",
            return_value=client,
        ):
            call_command(
                "sync_api_football_recent",
                **arguments,
            )

        return stdout.getvalue()

    def test_runs_with_current_collector_without_attribute_error(self):
        client = self.make_client([
            FakeResponse(
                empty_fixtures(),
                daily_remaining=999,
            ),
        ])

        output = self.run_recent(client)

        self.assertEqual(client.session.get.call_count, 1)
        self.assertIn("RECENT SYNC RESULT", output)
        self.assertIn("Requests:            1", output)

    def test_max_requests_is_a_hard_boundary(self):
        client = self.make_client([
            FakeResponse(
                empty_fixtures(),
                daily_remaining=999,
            ),
        ])

        output = self.run_recent(
            client,
            days_back=1,
            days_forward=1,
            max_requests=1,
        )

        self.assertEqual(client.session.get.call_count, 1)
        self.assertEqual(client.request_count, 1)
        self.assertIn("Requests:            1", output)

    def test_daily_reserve_stops_without_network(self):
        client = self.make_client(
            daily_remaining=500,
        )

        output = self.run_recent(client)

        client.session.get.assert_not_called()
        self.assertEqual(client.request_count, 0)
        self.assertIn("Requests:            0", output)

    @patch(
        "data_collector.api_football.client.time.sleep"
    )
    def test_retry_attempt_is_guarded_and_stops_normally(
        self,
        _sleep,
    ):
        client = self.make_client(
            [
                FakeResponse(
                    empty_fixtures(),
                    daily_remaining=500,
                    status_code=429,
                ),
            ],
            daily_remaining=501,
            max_retries=1,
        )

        output = self.run_recent(client)

        self.assertEqual(client.session.get.call_count, 1)
        self.assertEqual(client.request_count, 1)
        self.assertIn("RECENT SYNC RESULT", output)
        self.assertIn("Daily remaining:     500", output)

    def test_repeated_run_is_idempotent(self):
        row = finished_fixture()
        discovery = {
            "response": [row],
        }
        detail = {
            "response": [row],
        }
        first_client = self.make_client([
            FakeResponse(discovery, daily_remaining=999),
            FakeResponse(detail, daily_remaining=998),
        ])

        first_output = self.run_recent(first_client)

        second_client = self.make_client([
            FakeResponse(discovery, daily_remaining=997),
        ])
        second_output = self.run_recent(second_client)

        self.assertEqual(first_client.session.get.call_count, 2)
        self.assertEqual(second_client.session.get.call_count, 1)
        self.assertEqual(Team.objects.count(), 2)
        self.assertEqual(Tournament.objects.count(), 1)
        self.assertEqual(Season.objects.count(), 1)
        self.assertEqual(Match.objects.count(), 1)
        self.assertEqual(ExternalMatchId.objects.count(), 1)
        # An empty detail list is not a real subresource observation.
        # Preserve the fixture and an explicitly observed empty events
        # timeline; do not fabricate empty stats, lineups or player rows.
        raw_types = set(RawMatchData.objects.values_list("data_type", flat=True))
        self.assertEqual(
            raw_types,
            {RawMatchData.DataType.FIXTURE, RawMatchData.DataType.EVENT},
        )
        self.assertEqual(RawMatchData.objects.count(), 2)
        self.assertIn("Detailed saved:      1", first_output)
        self.assertIn("Detailed saved:      0", second_output)

    def test_bounded_dry_run_reports_candidates_without_writes(self):
        row = finished_fixture()
        client = self.make_client([
            FakeResponse({"response": [row]}, daily_remaining=998),
        ])

        output = self.run_recent(
            client,
            days_forward=9,
            start_offset=9,
            dry_run=True,
        )

        self.assertEqual(client.session.get.call_count, 1)
        self.assertEqual(Match.objects.count(), 0)
        self.assertEqual(ExternalMatchId.objects.count(), 0)
        self.assertIn('"new_fixture_candidates": 1', output)
        self.assertIn('"database_writes": 0', output)
        self.assertIn('"requests": 1', output)

    def test_priority_batch_is_capped_and_resumable(self):
        known_team = Team.objects.create(name="Known empty team")
        ExternalTeamId.objects.create(
            team=known_team,
            provider="api_football",
            external_id="10",
        )
        rows = [
            scheduled_fixture(300, 30, 31),
            scheduled_fixture(100, 10, 11),
            scheduled_fixture(200, 20, 21),
        ]
        first_client = self.make_client([
            FakeResponse({"response": rows}, daily_remaining=998),
        ])

        first_output = self.run_recent(
            first_client,
            priority_order=True,
            max_new_fixtures=2,
            max_runtime_seconds=60,
        )

        self.assertEqual(
            set(ExternalMatchId.objects.values_list("external_id", flat=True)),
            {"100", "200"},
        )
        self.assertIn('"empty_schedule_team": 1', first_output)
        self.assertIn('"skipped_new_candidates": 1', first_output)
        self.assertIn('"reconciled_fixture_ids": 2', first_output)

        second_client = self.make_client([
            FakeResponse({"response": rows}, daily_remaining=997),
        ])
        second_output = self.run_recent(
            second_client,
            priority_order=True,
            max_new_fixtures=2,
            max_runtime_seconds=60,
        )

        self.assertEqual(ExternalMatchId.objects.count(), 3)
        self.assertIn('"created_fixtures": 1', second_output)
        self.assertIn('"refreshed_fixtures": 2', second_output)

    def test_kyiv_complete_days_expand_to_required_utc_dates_across_dst(self):
        from data_collector.management.commands.sync_api_football_recent import Command

        window = Command._calendar_window(
            datetime(2026, 10, 24, 20, 30, tzinfo=timezone.utc),
            "Europe/Kyiv",
            14,
        )

        self.assertEqual(str(window["local_start"]), "2026-10-25")
        self.assertEqual(str(window["local_end"]), "2026-11-07")
        self.assertEqual(window["start_utc"].isoformat(), "2026-10-24T21:00:00+00:00")
        self.assertEqual(window["end_utc"].isoformat(), "2026-11-07T22:00:00+00:00")
        self.assertEqual(str(window["utc_dates"][0]), "2026-10-24")
        self.assertEqual(str(window["utc_dates"][-1]), "2026-11-07")
        self.assertEqual(len(window["utc_dates"]), 15)

    def _run_calendar(self, client, marker, now, **options):
        with patch(
            "data_collector.management.commands.sync_api_football_recent.timezone.now",
            return_value=now,
        ):
            return self.run_recent(
                client,
                upcoming_local_days=14,
                calendar_timezone="Europe/Kyiv",
                calendar_marker=str(marker),
                **options,
            )

    def test_calendar_valid_empty_days_are_successful_and_persist_marker(self):
        responses = [
            FakeResponse(empty_fixtures(), daily_remaining=999 - offset)
            for offset in range(15)
        ]
        client = self.make_client(responses)
        with TemporaryDirectory() as temporary:
            marker = Path(temporary) / "calendar.json"
            output = self._run_calendar(
                client,
                marker,
                datetime(2026, 10, 24, 20, 30, tzinfo=timezone.utc),
            )
            payload = json.loads(marker.read_text(encoding="utf-8"))

        self.assertEqual(client.session.get.call_count, 15)
        self.assertEqual(payload["successful_date_calls"], 15)
        self.assertIn("status=success", output)
        self.assertIn("requested=15 successful=15", output)
        self.assertIn("provider_fixtures=0", output)

    def test_calendar_repeat_run_keeps_canonical_upsert_idempotent(self):
        row = scheduled_fixture(9001, 901, 902)
        now = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
        with TemporaryDirectory() as temporary:
            marker = Path(temporary) / "calendar.json"
            first = self.make_client([
                FakeResponse({"response": [row]}, daily_remaining=999 - offset)
                for offset in range(15)
            ])
            first_output = self._run_calendar(first, marker, now)
            second = self.make_client([
                FakeResponse({"response": [row]}, daily_remaining=900 - offset)
                for offset in range(15)
            ])
            second_output = self._run_calendar(second, marker, now)

        self.assertEqual(Match.objects.count(), 1)
        self.assertEqual(ExternalMatchId.objects.count(), 1)
        self.assertIn("created=1 refreshed=14", first_output)
        self.assertIn("created=0 refreshed=15", second_output)

    def test_calendar_partial_http_failure_is_not_success_and_keeps_marker(self):
        responses = [
            FakeResponse(empty_fixtures(), daily_remaining=999),
            FakeResponse(empty_fixtures(), daily_remaining=998, status_code=500),
        ]
        client = self.make_client(responses)
        with TemporaryDirectory() as temporary:
            marker = Path(temporary) / "calendar.json"
            previous = {"completed_at": "2026-10-20T00:00:00+00:00"}
            marker.write_text(json.dumps(previous), encoding="utf-8")
            stdout = StringIO()
            with self.assertRaises(CommandError), patch(
                "data_collector.management.commands.sync_api_football_recent.timezone.now",
                return_value=datetime(2026, 10, 24, 21, 30, tzinfo=timezone.utc),
            ), patch(
                "data_collector.api_football.global_collector.ApiFootballClient",
                return_value=client,
            ):
                call_command(
                    "sync_api_football_recent",
                    days_back=0,
                    days_forward=0,
                    upcoming_local_days=14,
                    calendar_marker=str(marker),
                    min_available_memory_mb=0,
                    request_interval=0,
                    stdout=stdout,
                )

            self.assertEqual(json.loads(marker.read_text()), previous)
            output = stdout.getvalue()

        self.assertIn("status=not_collected", output)
        self.assertIn("latest_success=2026-10-20T00:00:00+00:00", output)

    def test_calendar_quota_stop_is_not_success_and_writes_no_marker(self):
        client = self.make_client(daily_remaining=500)
        with TemporaryDirectory() as temporary:
            marker = Path(temporary) / "calendar.json"
            stdout = StringIO()
            with self.assertRaises(CommandError), patch(
                "data_collector.management.commands.sync_api_football_recent.timezone.now",
                return_value=datetime(2026, 10, 24, 21, 30, tzinfo=timezone.utc),
            ), patch(
                "data_collector.api_football.global_collector.ApiFootballClient",
                return_value=client,
            ):
                call_command(
                    "sync_api_football_recent",
                    days_back=0,
                    days_forward=0,
                    upcoming_local_days=14,
                    calendar_marker=str(marker),
                    min_available_memory_mb=0,
                    request_interval=0,
                    stdout=stdout,
                )

            self.assertFalse(marker.exists())
            output = stdout.getvalue()

        client.session.get.assert_not_called()
        self.assertIn("requested=0 successful=0", output)
        self.assertIn("blocks=quota_unavailable", output)
