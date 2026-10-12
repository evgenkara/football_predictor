from contextlib import nullcontext
from datetime import date
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.test import SimpleTestCase

from data_collector.api_football.client import (
    ApiFootballClient,
)
from data_collector.api_football.global_collector import (
    GlobalApiFootballCollector,
)
from data_collector.management.commands.collect_api_football_global import (
    Command,
)
from data_collector.models import (
    ApiFootballHistoricalCursor,
)


class FakeResponse:

    status_code = 200
    text = ""

    def __init__(
        self,
        daily_remaining,
        data=None,
        status_code=200,
    ):
        self.status_code = status_code
        self.headers = {
            "x-ratelimit-requests-remaining": (
                str(daily_remaining)
            ),
        }
        self._data = data or {
            "paging": {
                "total": 1,
            },
            "response": [],
        }

    def json(self):
        return self._data


def make_cursor(
    phase=(
        ApiFootballHistoricalCursor
        .Phase
        .DISCOVERY
    ),
    current_fixture_ids=None,
):
    return SimpleNamespace(
        key="quota-test",
        start_date=date(2024, 1, 1),
        end_date=date(2024, 1, 2),
        next_date=date(2024, 1, 2),
        phase=phase,
        current_fixture_ids=(
            current_fixture_ids or []
        ),
        dates_completed=0,
        fixtures_discovered=0,
        detail_batches_completed=0,
        detailed_fixtures_saved=0,
        api_requests_used=0,
        last_error="",
        last_run_at=None,
        completed_at=None,
        save=Mock(),
    )


class HistoricalQuotaGuardTest(SimpleTestCase):

    def make_collector(
        self,
        cursor,
        remaining,
        response_remaining=100,
        max_requests=7000,
        max_retries=0,
    ):
        temporary_directory = (
            TemporaryDirectory()
        )
        self.addCleanup(
            temporary_directory.cleanup
        )

        client = ApiFootballClient(
            api_key="test-key",
            cache_dir=temporary_directory.name,
            min_request_interval=0,
            max_retries=max_retries,
        )
        client.daily_remaining = remaining
        client.session.get = Mock(
            return_value=FakeResponse(
                response_remaining
            )
        )

        logs = []
        collector = GlobalApiFootballCollector(
            cursor=cursor,
            max_requests=max_requests,
            request_interval=0.25,
            daily_reserve=100,
            logger=logs.append,
            client=client,
        )

        return collector, client, logs

    def test_equal_reserve_stops_without_network_and_saves_cursor(
        self,
    ):
        cursor = make_cursor()
        original_state = (
            cursor.next_date,
            cursor.phase,
            list(cursor.current_fixture_ids),
        )
        collector, client, logs = (
            self.make_collector(
                cursor=cursor,
                remaining=100,
            )
        )

        result = collector.run()

        client.session.get.assert_not_called()
        self.assertEqual(
            (
                cursor.next_date,
                cursor.phase,
                cursor.current_fixture_ids,
            ),
            original_state,
        )
        self.assertEqual(cursor.last_error, "")
        self.assertGreaterEqual(
            cursor.save.call_count,
            2,
        )
        self.assertEqual(
            result["stop_reason"],
            "daily_reserve",
        )
        self.assertIn(
            (
                "Daily quota reserve reached: "
                "remaining=100, reserve=100. "
                "Historical backfill paused safely."
            ),
            logs,
        )

    @patch(
        "data_collector.api_football.global_collector.transaction.atomic",
        return_value=nullcontext(),
    )
    def test_101_allows_one_request_then_100_stops(
        self,
        _atomic,
    ):
        cursor = make_cursor()
        collector, client, _logs = (
            self.make_collector(
                cursor=cursor,
                remaining=101,
                response_remaining=100,
            )
        )

        result = collector.run()

        self.assertEqual(
            client.session.get.call_count,
            1,
        )
        self.assertEqual(
            result["requests_this_run"],
            1,
        )
        self.assertEqual(
            result["daily_remaining"],
            100,
        )
        self.assertEqual(
            result["stop_reason"],
            "daily_reserve",
        )
        self.assertEqual(
            cursor.next_date,
            date(2024, 1, 1),
        )
        self.assertEqual(
            cursor.phase,
            (
                ApiFootballHistoricalCursor
                .Phase
                .DISCOVERY
            ),
        )
        self.assertEqual(cursor.dates_completed, 1)
        self.assertEqual(cursor.last_error, "")

    @patch(
        "data_collector.api_football.global_collector.transaction.atomic",
        return_value=nullcontext(),
    )
    def test_unknown_remaining_allows_request(
        self,
        _atomic,
    ):
        cursor = make_cursor()
        collector, client, _logs = (
            self.make_collector(
                cursor=cursor,
                remaining=None,
                response_remaining=100,
            )
        )

        result = collector.run()

        self.assertEqual(
            client.session.get.call_count,
            1,
        )
        self.assertEqual(
            result["stop_reason"],
            "daily_reserve",
        )

    @patch(
        "data_collector.api_football.global_collector.transaction.atomic",
        return_value=nullcontext(),
    )
    def test_restart_after_reset_resumes_at_next_date(
        self,
        _atomic,
    ):
        cursor = make_cursor()
        first, first_client, _first_logs = (
            self.make_collector(
                cursor=cursor,
                remaining=101,
                response_remaining=100,
            )
        )

        first_result = first.run()

        self.assertEqual(
            first_result["stop_reason"],
            "daily_reserve",
        )
        self.assertEqual(
            first_client.session.get.call_args.kwargs[
                "params"
            ]["date"],
            "2024-01-02",
        )

        second, second_client, _second_logs = (
            self.make_collector(
                cursor=cursor,
                remaining=101,
                response_remaining=100,
            )
        )

        second_result = second.run()

        self.assertEqual(
            second_client.session.get.call_count,
            1,
        )
        self.assertEqual(
            second_client.session.get.call_args.kwargs[
                "params"
            ]["date"],
            "2024-01-01",
        )
        self.assertEqual(
            second_result["stop_reason"],
            "completed",
        )
        self.assertEqual(cursor.dates_completed, 2)
        self.assertEqual(
            cursor.phase,
            (
                ApiFootballHistoricalCursor
                .Phase
                .COMPLETE
            ),
        )

    def test_max_requests_stops_before_daily_reserve(
        self,
    ):
        cursor = make_cursor()
        collector, client, _logs = (
            self.make_collector(
                cursor=cursor,
                remaining=500,
                max_requests=1,
            )
        )
        client.request_count = 1

        result = collector.run()

        client.session.get.assert_not_called()
        self.assertEqual(
            result["stop_reason"],
            "max_requests",
        )
        self.assertEqual(
            cursor.next_date,
            date(2024, 1, 2),
        )

    def test_reserve_pause_preserves_mid_details_sequence(
        self,
    ):
        fixture_ids = [
            str(value)
            for value in range(1, 22)
        ]
        cursor = make_cursor(
            phase=(
                ApiFootballHistoricalCursor
                .Phase
                .DETAILS
            ),
            current_fixture_ids=fixture_ids,
        )
        collector, client, _logs = (
            self.make_collector(
                cursor=cursor,
                remaining=101,
                response_remaining=100,
            )
        )

        with patch.object(
            collector,
            "_pending_fixture_ids",
            return_value=fixture_ids,
        ), patch.object(
            collector,
            "_store_detail_batch",
            return_value=20,
        ):
            result = collector.run()

        self.assertEqual(
            client.session.get.call_count,
            1,
        )
        self.assertEqual(
            result["stop_reason"],
            "daily_reserve",
        )
        self.assertEqual(
            cursor.phase,
            (
                ApiFootballHistoricalCursor
                .Phase
                .DETAILS
            ),
        )
        self.assertEqual(
            cursor.current_fixture_ids,
            fixture_ids,
        )
        self.assertEqual(
            cursor.detail_batches_completed,
            1,
        )
        self.assertEqual(
            cursor.detailed_fixtures_saved,
            20,
        )

    @patch(
        "data_collector.api_football.client.time.sleep"
    )
    def test_retry_attempt_is_also_guarded(
        self,
        _sleep,
    ):
        cursor = make_cursor()
        collector, client, _logs = (
            self.make_collector(
                cursor=cursor,
                remaining=101,
                response_remaining=100,
                max_retries=1,
            )
        )
        client.session.get.return_value = (
            FakeResponse(
                daily_remaining=100,
                status_code=429,
            )
        )

        result = collector.run()

        self.assertEqual(
            client.session.get.call_count,
            1,
        )
        self.assertEqual(
            result["stop_reason"],
            "daily_reserve",
        )
        self.assertEqual(cursor.last_error, "")


class CollectGlobalCommandArgumentsTest(SimpleTestCase):

    def parse(self, *arguments):
        command = Command()
        parser = command.create_parser(
            "manage.py",
            "collect_api_football_global",
        )
        return parser.parse_args(arguments)

    def test_daily_reserve_defaults_to_100(self):
        options = self.parse()

        self.assertEqual(
            options.daily_reserve,
            100,
        )

    def test_daily_reserve_accepts_integer(self):
        options = self.parse(
            "--max-requests",
            "7000",
            "--request-interval",
            "0.25",
            "--daily-reserve",
            "100",
        )

        self.assertEqual(options.max_requests, 7000)
        self.assertEqual(options.request_interval, 0.25)
        self.assertEqual(options.daily_reserve, 100)

class MatchRefreshCanonicalKickoffTest(SimpleTestCase):

    def test_refresh_updates_kickoff_even_with_legacy_sofascore_id(
        self,
    ):
        collector = SimpleNamespace(
            _canonical_status=Mock(
                return_value="scheduled"
            ),
            _base_fixture=Mock(
                return_value={
                    "fixture_id": "1569943",
                }
            ),
        )

        match = SimpleNamespace(
            sofascore_id=999999,
            status="",
            home_score=None,
            away_score=None,
            start_timestamp=None,
            raw_data={
                "legacy": True,
            },
            save=Mock(),
        )

        row = {
            "fixture": {
                "id": 1569943,
                "date": "2026-09-28T18:30:00+00:00",
                "status": {
                    "short": "NS",
                },
            },
            "goals": {
                "home": None,
                "away": None,
            },
        }

        GlobalApiFootballCollector._refresh_match(
            collector,
            match,
            row,
        )

        self.assertEqual(
            match.start_timestamp.isoformat(),
            "2026-09-28T18:30:00+00:00",
        )

        self.assertEqual(
            match.status,
            "scheduled",
        )

        self.assertEqual(
            match.raw_data["api_football"],
            {
                "fixture_id": "1569943",
            },
        )

        match.save.assert_called_once()

        self.assertIn(
            "start_timestamp",
            match.save.call_args.kwargs[
                "update_fields"
            ],
        )
