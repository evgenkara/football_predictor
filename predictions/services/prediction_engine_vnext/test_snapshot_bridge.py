import unittest

from copy import deepcopy
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import Mock

from .test_api_football_adapter import NOW, sample
from .snapshot_bridge import evaluate_snapshot


KICKOFF = NOW + timedelta(hours=24)


def make_snapshot(
    fixture_id="98765",
    mapped_ids=("98765",),
):
    graph = Mock()
    graph.filter.return_value.values_list.return_value = (
        list(mapped_ids)
    )

    raw = sample()
    raw["response"][0]["fixture"]["date"] = (
        KICKOFF.isoformat()
    )

    return SimpleNamespace(
        id=100,
        match_id=42,
        match=SimpleNamespace(external_ids=graph),
        fixture_id=fixture_id,
        kickoff=KICKOFF,
        captured_at=NOW - timedelta(minutes=10),
        available=True,
        raw_data=raw,
    )


class SnapshotBridgeTests(unittest.TestCase):

    def evaluate(self, snap):
        return evaluate_snapshot(snap, as_of=NOW)

    def test_string_fixture_id(self):
        result = self.evaluate(make_snapshot())

        self.assertEqual(result["status"], "OK")
        self.assertEqual(
            set(result["markets"]),
            {"1X2", "OU25", "BTTS"},
        )

    def test_wrong_stored_fixture(self):
        snap = make_snapshot(fixture_id="12345")
        self.assertEqual(
            self.evaluate(snap)["status"],
            "FIXTURE_ID_MISMATCH",
        )

    def test_wrong_external_mapping(self):
        snap = make_snapshot(mapped_ids=("12345",))
        self.assertEqual(
            self.evaluate(snap)["status"],
            "IDENTITY_GRAPH_MISMATCH",
        )

    def test_conflicting_external_mapping(self):
        snap = make_snapshot(
            mapped_ids=("98765", "12345"),
        )
        self.assertEqual(
            self.evaluate(snap)["status"],
            "IDENTITY_GRAPH_MISMATCH",
        )

    def test_invalid_stored_id(self):
        snap = make_snapshot(fixture_id="INVALID")
        self.assertEqual(
            self.evaluate(snap)["status"],
            "INVALID_STORED_FIXTURE_ID",
        )

    def test_raw_kickoff_mismatch(self):
        snap = make_snapshot()
        snap.raw_data = deepcopy(snap.raw_data)

        snap.raw_data["response"][0]["fixture"]["date"] = (
            (KICKOFF + timedelta(hours=1)).isoformat()
        )

        self.assertEqual(
            self.evaluate(snap)["status"],
            "RAW_KICKOFF_MISMATCH",
        )

    def test_future_snapshot(self):
        snap = make_snapshot()
        snap.captured_at = NOW + timedelta(seconds=1)

        self.assertEqual(
            self.evaluate(snap)["status"],
            "FUTURE_SNAPSHOT",
        )
