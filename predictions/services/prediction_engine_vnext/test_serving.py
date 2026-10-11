import unittest

from datetime import timedelta
from copy import deepcopy

from .serving import predict_snapshot
from .test_api_football_adapter import NOW
from .test_snapshot_bridge import make_snapshot


class ServingTests(unittest.TestCase):

    def setUp(self):
        self.snap = make_snapshot()
        self.snap.match.start_timestamp = self.snap.kickoff

    def test_ready(self):
        result = predict_snapshot(self.snap, as_of=NOW)

        self.assertEqual(result["status"], "READY")
        self.assertEqual(
            set(result["markets"]),
            {"1X2", "OU25", "BTTS"},
        )
        self.assertEqual(result["official_pick"], "NO_PICK")

    def test_probabilities(self):
        result = predict_snapshot(self.snap, as_of=NOW)

        for market in result["markets"].values():
            self.assertAlmostEqual(
                sum(market["probabilities"].values()),
                1.0,
            )

    def test_schedule_change(self):
        self.snap.match.start_timestamp += timedelta(hours=1)

        result = predict_snapshot(self.snap, as_of=NOW)

        self.assertEqual(
            result["reason"], "SCHEDULE_CHANGED"
        )

    def test_after_kickoff(self):
        result = predict_snapshot(
            self.snap,
            as_of=self.snap.kickoff,
        )
        self.assertEqual(result["reason"], "AFTER_KICKOFF")

    def test_future_source_update(self):
        self.snap.source_updated_at = NOW + timedelta(minutes=1)

        result = predict_snapshot(self.snap, as_of=NOW)

        self.assertEqual(
            result["reason"], "FUTURE_SOURCE_UPDATE"
        )

    def test_empty_response(self):
        self.snap.raw_data = deepcopy(self.snap.raw_data)
        self.snap.raw_data["response"] = []

        result = predict_snapshot(self.snap, as_of=NOW)

        self.assertEqual(
            result["reason"],
            "EMPTY_OR_MULTIPLE_RESPONSE",
        )
