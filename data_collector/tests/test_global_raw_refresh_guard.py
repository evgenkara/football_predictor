from contextlib import nullcontext
from unittest.mock import Mock, patch

from django.test import SimpleTestCase

from football.models import RawMatchData
from data_collector.api_football.global_collector import (
    GlobalApiFootballCollector,
)


def payload(ids=(101, 202), xg=True, shots=10, extra=False):
    blocks = []

    for team_id in ids:
        stats = [
            {"type": "Total Shots", "value": shots},
            {"type": "Corner Kicks", "value": 5},
        ]

        if xg:
            stats.append({
                "type": "expected_goals",
                "value": "1.25",
            })

        if extra:
            stats.append({
                "type": "Ball Possession",
                "value": "50%",
            })

        blocks.append({
            "team": {"id": team_id},
            "statistics": stats,
        })

    return {"response": blocks}


class RawRefreshGuardTests(SimpleTestCase):

    def check_refresh(self, old, new, expected_update):
        raw = Mock()
        raw.data = old
        raw.normalization_status = "empty"
        raw.normalization_attempts = 3
        raw.normalization_error = "previous"
        raw.normalized_at = "previous_timestamp"

        qs = Mock()
        qs.get_or_create.return_value = (raw, False)

        with (
            patch(
                "django.db.transaction.atomic",
                return_value=nullcontext(),
            ),
            patch.object(
                RawMatchData.objects,
                "select_for_update",
                return_value=qs,
            ),
        ):
            GlobalApiFootballCollector._store_raw(
                "test-match",
                RawMatchData.DataType.STATISTICS,
                new,
            )

        self.assertEqual(
            raw.save.called,
            expected_update,
        )

        self.assertEqual(
            raw.data,
            new if expected_update else old,
        )

        if expected_update:
            self.assertEqual(
                raw.normalization_status,
                RawMatchData.NormalizationStatus.PENDING,
            )
            self.assertEqual(raw.normalization_attempts, 0)
            self.assertEqual(raw.normalization_error, "")
            self.assertIsNone(raw.normalized_at)

    def test_empty_to_full(self):
        self.check_refresh(
            {"response": []}, payload(), True,
        )

    def test_empty_to_empty(self):
        self.check_refresh(
            {"response": []},
            {"response": []},
            False,
        )

    def test_identical_response(self):
        p = payload()
        self.check_refresh(p, p, False)

    def test_numeric_values_change(self):
        self.check_refresh(
            payload(shots=10),
            payload(shots=12),
            True,
        )

    def test_new_fields_added(self):
        self.check_refresh(
            payload(),
            payload(extra=True),
            True,
        )

    def test_xg_disappears(self):
        self.check_refresh(
            payload(xg=True),
            payload(xg=False),
            False,
        )

    def test_team_identity_changes(self):
        self.check_refresh(
            payload(),
            payload(ids=(101, 303)),
            False,
        )

    def test_duplicate_team_ids(self):
        self.check_refresh(
            payload(),
            payload(ids=(101, 101)),
            False,
        )

    def test_field_removed(self):
        self.check_refresh(
            payload(extra=True),
            payload(extra=False),
            False,
        )


class BackfillGuardRoutingTests(SimpleTestCase):

    def test_detail_statistics_use_guarded_writer(self):
        from data_collector.management.commands.backfill_api_football import (
            store_fixture_detail,
        )

        match = object()
        stats = [
            {"team": {"id": 101}, "statistics": [
                {"type": "Total Shots", "value": 10},
            ]},
            {"team": {"id": 202}, "statistics": [
                {"type": "Total Shots", "value": 8},
            ]},
        ]

        with (
            patch.object(
                RawMatchData.objects, "update_or_create"
            ) as event_writer,
            patch.object(
                GlobalApiFootballCollector, "_store_raw"
            ) as guarded_writer,
        ):
            result = store_fixture_detail(
                match, "fixture-123",
                {"response": [{"statistics": stats}]},
            )

        self.assertTrue(result)
        self.assertEqual(event_writer.call_count, 1)
        guarded_writer.assert_called_once()

        args = guarded_writer.call_args.args
        self.assertIs(args[0], match)
        self.assertEqual(
            args[1], RawMatchData.DataType.STATISTICS
        )
        self.assertEqual(args[2]["response"], stats)
