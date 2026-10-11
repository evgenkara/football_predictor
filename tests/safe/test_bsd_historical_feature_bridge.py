import gzip
import importlib
import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from scripts.provider_research.bsd_historical_feature_bridge import (
    OBSERVED,
    RETROSPECTIVE,
    build_indices,
    build_target,
    normalize_player_stats,
    strict_actual_xg,
    write_jsonl_gz,
)
from scripts.provider_research.export_bsd_historical_feature_inputs import (
    frozen_graph,
    normalize_api_lineups,
    normalize_api_players,
)


def stamp(day, hour=0):
    return f"2026-01-{day:02d}T{hour:02d}:00:00Z"


def stats(value, *, xg=True):
    return {
        "useful": True,
        "strict_actual_xg": xg,
        "home_xg": value if xg else None,
        "away_xg": value + 0.5 if xg else None,
        "home_shots": value * 10,
        "away_shots": value * 10 + 1,
    }


def source(match_id, day, value, fetched_day, extra_observations=None):
    observations = [{
        "snapshot_id": match_id,
        "capability": "statistics",
        "fetched_at": stamp(fetched_day),
        "normalized": stats(value),
    }]
    observations.extend(extra_observations or [])
    return {
        "match_id": match_id,
        "kickoff": stamp(day),
        "home_team_id": 1,
        "away_team_id": 2,
        "observations": observations,
    }


def target():
    return {
        "match_id": 999,
        "kickoff": stamp(20),
        "prediction_cutoff": stamp(19),
        "target_kind": "historical_candidate",
        "home_team_id": 1,
        "away_team_id": 2,
        "home_team": "Home",
        "away_team": "Away",
        "tournament": "League",
    }


class XgAndPlayerTests(unittest.TestCase):
    def test_only_explicit_non_estimated_xg_is_accepted(self):
        payload = {
            "xg_estimated": False,
            "stats": {
                "home": {"expected_goals": 0.0},
                "away": {"expected_goals": 1.2},
            },
        }
        self.assertEqual(strict_actual_xg(payload), (0.0, 1.2))
        payload["xg_estimated"] = True
        self.assertIsNone(strict_actual_xg(payload))
        payload.pop("xg_estimated")
        self.assertIsNone(strict_actual_xg(payload))

    def test_conflicting_structured_estimated_flag_is_rejected(self):
        payload = {
            "xg_estimated": False,
            "stats": {
                "home": {"expected_goals": 0.8,
                         "xg": {"actual": 0.8, "estimated": True}},
                "away": {"expected_goals": 1.1,
                         "xg": {"actual": 1.1, "estimated": True}},
            },
        }
        self.assertIsNone(strict_actual_xg(payload))

    def test_player_xg_is_not_used_without_estimation_evidence(self):
        normalized = normalize_player_stats({"player_stats": [
            {"team_id": 10, "player_id": 1, "minutes_played": 90,
             "rating": 7, "expected_goals": 4.2, "expected_assists": 0.2},
            {"team_id": 20, "player_id": 2, "minutes_played": 90,
             "rating": 6, "expected_goals": 3.1, "expected_assists": 0.1},
        ]})
        self.assertTrue(normalized["useful"])
        self.assertNotIn("expected_goals", normalized["teams"]["10"])


class CausalFeatureTests(unittest.TestCase):
    def test_rolling_windows_are_prior_only_and_mathematically_correct(self):
        rows = [source(i, i, float(i), i + 1) for i in range(1, 7)]
        result = build_target(
            target(), build_indices(rows), {}, OBSERVED,
            datetime(2026, 1, 30, tzinfo=timezone.utc),
        )
        home = result["bsd"]["home"]
        self.assertEqual(home["last_3"]["metrics"]["xg_for"]["value"], 5.0)
        self.assertEqual(home["last_5"]["metrics"]["xg_for"]["value"], 4.0)
        self.assertEqual(home["last_10"]["metrics"]["xg_for"]["observations"], 6)
        self.assertNotIn(999, home["last_10"]["match_ids"])

    def test_post_cutoff_receipt_is_retrospective_only(self):
        rows = [source(1, 1, 2.0, 21)]
        index = build_indices(rows)
        snapshot = datetime(2026, 1, 30, tzinfo=timezone.utc)
        observed = build_target(target(), index, {}, OBSERVED, snapshot)
        retrospective = build_target(target(), index, {}, RETROSPECTIVE, snapshot)
        self.assertIsNone(
            observed["bsd"]["home"]["last_3"]["metrics"]["xg_for"]["value"]
        )
        self.assertEqual(
            retrospective["bsd"]["home"]["last_3"]["metrics"]["xg_for"]["value"],
            2.0,
        )
        self.assertFalse(retrospective["prospective_scoring_allowed"])

    def test_latest_post_cutoff_update_cannot_replace_observed_receipt(self):
        later = {
            "snapshot_id": 2, "capability": "statistics",
            "fetched_at": stamp(21), "normalized": stats(9.0),
        }
        rows = [source(1, 1, 1.0, 2, [later])]
        result = build_target(
            target(), build_indices(rows), {}, OBSERVED,
            datetime(2026, 1, 30, tzinfo=timezone.utc),
        )
        self.assertEqual(
            result["bsd"]["home"]["last_3"]["metrics"]["xg_for"]["value"], 1.0
        )

    def test_match_not_completed_by_cutoff_is_excluded_in_both_domains(self):
        late_source = source(1, 19, 7.0, 21)
        snapshot = datetime(2026, 1, 30, tzinfo=timezone.utc)
        for domain in (OBSERVED, RETROSPECTIVE):
            result = build_target(
                target(), build_indices([late_source]), {}, domain, snapshot,
            )
            self.assertEqual(
                result["bsd"]["home"]["last_3"]["matches_considered"], 0
            )

    def test_missing_is_not_zero(self):
        row = source(1, 1, 1.0, 2)
        row["observations"][0]["normalized"]["home_possession"] = None
        result = build_target(
            target(), build_indices([row]), {}, OBSERVED,
            datetime(2026, 1, 30, tzinfo=timezone.utc),
        )
        metric = result["bsd"]["home"]["last_3"]["metrics"]["possession_for"]
        self.assertIsNone(metric["value"])
        self.assertEqual(metric["observations"], 0)
        self.assertEqual(metric["missing"], 3)

    def test_lineup_stability_uses_only_prior_observed_starting_elevens(self):
        rows = []
        starters = [list(range(1, 12)), list(range(2, 13)), list(range(2, 13))]
        for match_id, ids in enumerate(starters, 1):
            lineup = {
                "snapshot_id": 100 + match_id, "capability": "lineups",
                "fetched_at": stamp(match_id + 1),
                "normalized": {
                    "useful": True, "home_starter_ids": ids,
                    "away_starter_ids": list(range(20, 31)),
                    "home_provider_team_id": 10, "away_provider_team_id": 20,
                },
            }
            rows.append(source(match_id, match_id, 1.0, match_id + 1, [lineup]))
        result = build_target(
            target(), build_indices(rows), {}, OBSERVED,
            datetime(2026, 1, 30, tzinfo=timezone.utc),
        )
        stability = result["bsd"]["home"]["last_3"]["lineup_stability"]
        self.assertAlmostEqual(stability["value"], ((10 / 12) + 1) / 2)
        self.assertEqual(stability["observations"], 2)


class IdentityAndReproducibilityTests(unittest.TestCase):
    def test_duplicate_canonical_identity_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "coverage.gz"
            base = {
                "canonical_match_id": 5, "identity_safe": True,
                "identity_version": "v3", "capability": "statistics",
                "content_sha256": "a" * 64,
            }
            write_jsonl_gz(path, [
                {**base, "bsd_event_id": "10", "snapshot_id": 1},
                {**base, "bsd_event_id": "11", "snapshot_id": 2},
            ])
            with self.assertRaisesRegex(ValueError, "multiple BSD identities"):
                frozen_graph(path)

    def test_unsafe_frozen_identity_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "coverage.gz"
            write_jsonl_gz(path, [{
                "canonical_match_id": 5, "identity_safe": False,
                "identity_version": "v3", "capability": "statistics",
                "content_sha256": "a" * 64, "bsd_event_id": "10",
                "snapshot_id": 1,
            }])
            with self.assertRaisesRegex(ValueError, "not safe"):
                frozen_graph(path)

    def test_api_comparison_normalizers_preserve_sides_and_missingness(self):
        lineups = normalize_api_lineups({"response": [
            {"team": {"id": 10}, "startXI": [{"player": {"id": 1}}]},
            {"team": {"id": 20}, "startXI": [{"player": {"id": 2}}]},
        ]}, 10, 20)
        self.assertEqual(lineups["home_starter_ids"], [1])
        players = normalize_api_players({"response": [{
            "team": {"id": 10},
            "players": [{"player": {"id": 1}, "statistics": [{
                "games": {"minutes": 90, "rating": "7.0"},
                "passes": {"key": 0}, "shots": {"total": 0, "on": 0},
                "tackles": {"total": None, "interceptions": None},
            }]}],
        }, {
            "team": {"id": 20},
            "players": [{"player": {"id": 2}, "statistics": [{
                "games": {"minutes": 90, "rating": "6.0"},
                "passes": {}, "shots": {}, "tackles": {},
            }]}],
        }]})
        self.assertEqual(players["teams"]["10"]["shots"], 0)
        self.assertIsNone(players["teams"]["20"]["shots"])

    def test_deterministic_gzip_has_stable_sha256(self):
        with tempfile.TemporaryDirectory() as directory:
            first, second = Path(directory) / "a.gz", Path(directory) / "b.gz"
            rows = [{"domain": OBSERVED, "value": None, "zero": 0}]
            write_jsonl_gz(first, rows)
            write_jsonl_gz(second, rows)
            self.assertEqual(first.read_bytes(), second.read_bytes())

    def test_core_builder_imports_without_postgres_or_django(self):
        module_name = "scripts.provider_research.bsd_historical_feature_bridge"
        source_text = Path(sys.modules[module_name].__file__).read_text(encoding="utf-8")
        self.assertNotIn("import psycopg", source_text)
        self.assertNotIn("import django", source_text)
        self.assertNotIn("django.", source_text)
        self.assertIsNotNone(importlib.import_module(module_name))


if __name__ == "__main__":
    unittest.main()
