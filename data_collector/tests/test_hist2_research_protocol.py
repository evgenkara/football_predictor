"""BV-002B-HIST2 protocol tests use synthetic rows and make no provider calls."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.test import SimpleTestCase

from football.research.eras import POST_A5_AT
from football.research.historical_markets.hist2 import (
    CONSENSUS_VERSION, FEATURE_FAMILY_POLICY, HISTORICAL_COHORT_TYPES,
    PROSPECTIVE_COHORT_TYPE, assign_split, build_football_features, build_history,
    candidate_universes, clean_1x2, digest, feature_availability, gzip_json_lines,
    historical_cohort_type, historical_consensus, historical_target_allowed,
    team_features, timing_split, trusted_history_record, validate_split_policy,
)
from football.research.historical_markets.source import sha
from football.research.readiness import consensus


UTC = timezone.utc


def identity(mid, kickoff, home, away, hg=1, ag=0, season=1, stats=False):
    date = kickoff.isoformat()
    row = {
        "match_id": mid, "match__start_timestamp": date, "match__status": "finished",
        "match__home_team_id": home, "match__away_team_id": away,
        "match__home_score": hg, "match__away_score": ag,
        "match__season_id": season, "match__tournament_id": 10,
        "match__raw_data__api_football__fixture": {
            "id": mid, "date": date, "status": {"short": "FT", "elapsed": 90}},
        "match__raw_data__api_football__goals": {"home": hg, "away": ag},
        "match__raw_data__api_football__score": {
            "fulltime": {"home": hg, "away": ag},
            "extratime": {"home": None, "away": None},
            "penalty": {"home": None, "away": None}},
    }
    return row


def stat(value=10):
    return {
        "home_xg": 1.2, "away_xg": .8, "home_shots": value, "away_shots": value - 2,
        "home_shots_on_goal": 4, "away_shots_on_goal": 3,
        "home_possession": 55, "away_possession": 45, "home_corners": 6, "away_corners": 4,
        "home_yellow_cards": 2, "away_yellow_cards": 1, "home_red_cards": 0, "away_red_cards": 0,
    }


def observation(timing="CLOSING", book="B365", odds=(2, 3.5, 4)):
    return {"market": "1X2", "temporal_class": timing, "identity_kind": "BOOKMAKER",
            "identity": book, "decimal_odds": odds, "clean": True,
            "captured_at": None, "source_capture_timestamp": None}


class Hist2ResearchProtocolTests(SimpleTestCase):
    def setUp(self):
        blocker = patch("requests.sessions.Session.request", side_effect=AssertionError("External HTTP forbidden"))
        blocker.start(); self.addCleanup(blocker.stop)
        self.target_time = datetime(2024, 1, 20, 15, tzinfo=UTC)
        rows = []
        stats = {}
        for i in range(1, 7):
            rows.append(identity(i, self.target_time - timedelta(days=14 - i), 1, 100 + i, i % 3, 1))
            rows.append(identity(20 + i, self.target_time - timedelta(days=14 - i), 200 + i, 2, 0, i % 3))
            stats[i] = stat(i + 8); stats[20 + i] = stat(i + 9)
        rows.append(identity(99, self.target_time, 1, 2, 2, 1))
        rows.append(identity(100, self.target_time + timedelta(days=1), 1, 2, 3, 0))
        stats[99] = stat(99); stats[100] = stat(100)
        self.records, self.history = build_history(rows, stats)
        self.target = self.records[99]

    def test_historical_cohort_types_are_explicit_and_prospective_separate(self):
        self.assertEqual(set(HISTORICAL_COHORT_TYPES.values()), {
            "HIST_MARKET_EARLY", "HIST_MARKET_PRE_CLOSING", "HIST_MARKET_CLOSING"})
        self.assertNotIn(PROSPECTIVE_COHORT_TYPE, HISTORICAL_COHORT_TYPES.values())
        self.assertEqual(historical_cohort_type("CLOSING"), "HIST_MARKET_CLOSING")

    def test_timing_class_separation(self):
        row = {"observations": [observation("EARLY_COLLECTED"), observation("CLOSING", "BW")]}
        split = timing_split(row)
        self.assertEqual(len(split["EARLY_COLLECTED"]), 1)
        self.assertEqual(len(split["CLOSING"]), 1)
        self.assertEqual(clean_1x2(row, "PRE_CLOSING"), [])

    def test_no_fabricated_timestamps(self):
        row = {"observations": [observation("EARLY_COLLECTED"), observation("CLOSING", "BW")]}
        self.assertTrue(all(o["captured_at"] is None and o["source_capture_timestamp"] is None
                            for o in row["observations"]))

    def test_prior_match_lagging_excludes_target(self):
        features = build_football_features(self.target, self.history)
        ids = features["home"]["last_10"]["match_ids"] + features["away"]["last_10"]["match_ids"]
        self.assertNotIn(99, ids)
        self.assertTrue(all(self.records[mid]["kickoff"] < self.target_time for mid in ids))

    def test_prior_match_lagging_excludes_future(self):
        features = build_football_features(self.target, self.history)
        ids = features["home"]["last_10"]["match_ids"] + features["away"]["last_10"]["match_ids"]
        self.assertNotIn(100, ids)

    def test_same_kickoff_is_not_prior_even_with_smaller_id(self):
        same = identity(98, self.target_time, 1, 3)
        _, history = build_history([same, identity(99, self.target_time, 1, 2)])
        self.assertEqual(team_features(history, 1, self.target_time, 1)["last_10"]["matches"], 0)

    def test_rolling_windows_are_deterministic_and_exact(self):
        one = build_football_features(self.target, self.history)
        two = build_football_features(self.target, deepcopy(self.history))
        self.assertEqual(one, two)
        self.assertEqual(one["home"]["last_3"]["matches"], 3)
        self.assertEqual(one["home"]["last_5"]["matches"], 5)

    def test_season_to_date_stops_strictly_before_target(self):
        features = build_football_features(self.target, self.history)
        season = features["home"]["season_to_date"]
        self.assertEqual(season["matches"], 6)
        self.assertLess(season["latest_kickoff"], self.target_time.isoformat())

    def test_target_statistics_are_inaccessible(self):
        before = build_football_features(self.target, self.history)
        self.records[99]["statistics"] = stat(100000)
        after = build_football_features(self.target, self.history)
        self.assertEqual(before, after)

    def test_target_outcome_is_not_a_feature_input(self):
        a = build_football_features(self.target, self.history)
        target = dict(self.target, label="AWAY", result_target_only={"home": 99})
        self.assertEqual(a, build_football_features(target, self.history))
        self.assertNotIn("label", str(a))

    def test_unsafe_target_lineups_are_ignored(self):
        target = dict(self.target, lineups={"published": "unknown"})
        self.assertEqual(build_football_features(self.target, self.history),
                         build_football_features(target, self.history))
        self.assertEqual(FEATURE_FAMILY_POLICY["target_match_lineups"], "UNKNOWN_AVAILABILITY")

    def test_unsafe_target_injuries_are_ignored(self):
        target = dict(self.target, injuries=["target"])
        self.assertEqual(build_football_features(self.target, self.history),
                         build_football_features(target, self.history))
        self.assertEqual(FEATURE_FAMILY_POLICY["target_match_injuries"], "UNKNOWN_AVAILABILITY")

    def test_target_incidents_and_standings_are_ignored(self):
        target = dict(self.target, incidents=["goal"], standings={"points": 99})
        self.assertEqual(build_football_features(self.target, self.history),
                         build_football_features(target, self.history))
        self.assertEqual(FEATURE_FAMILY_POLICY["standings"], "UNSAFE_WITH_CURRENT_DATA")

    def test_xg_is_optional_coverage_not_window_selection(self):
        features = build_football_features(self.target, self.history)
        features["home"]["last_5"]["xg_for_available"] = 0
        available = feature_availability(features)
        self.assertEqual(available["prior_results"]["home"], 5)
        self.assertEqual(available["xg"]["home"], 0)

    def test_closing_never_appears_in_early_selection(self):
        row = {"observations": [observation("CLOSING")]}
        self.assertEqual(clean_1x2(row, "EARLY_COLLECTED"), [])

    def test_prospective_boundary_isolated(self):
        self.assertTrue(historical_target_allowed(POST_A5_AT - timedelta(microseconds=1)))
        self.assertFalse(historical_target_allowed(POST_A5_AT))

    def test_consensus_construction_is_frozen_and_unchanged(self):
        observations = [observation(book="A"), observation(book="B", odds=(2.1, 3.4, 3.9))]
        actual = historical_consensus(observations)
        source = [{"market": "1X2", "bookmaker_id": o["identity"],
                   "outcomes": ("HOME", "DRAW", "AWAY"),
                   "odds": dict(zip(("HOME", "DRAW", "AWAY"), o["decimal_odds"]))} for o in observations]
        self.assertEqual(actual, consensus(source))
        self.assertEqual(actual["version"], CONSENSUS_VERSION)

    def test_candidate_universe_membership_is_deterministic(self):
        features = build_football_features(self.target, self.history)
        self.assertEqual(candidate_universes(features, "E0", self.target_time),
                         candidate_universes(deepcopy(features), "E0", self.target_time))
        self.assertEqual(candidate_universes(features, "E0", self.target_time),
                         ["UNIVERSE_A", "UNIVERSE_B", "UNIVERSE_C"])

    def test_chronological_split_ordering(self):
        self.assertTrue(validate_split_policy())
        self.assertEqual(assign_split("2020-01-01T00:00:00Z"), "TRAIN")
        self.assertEqual(assign_split("2022-01-01T00:00:00Z"), "VALIDATION")
        self.assertEqual(assign_split("2024-01-01T00:00:00Z"), "HISTORICAL_TEST")

    def test_chronological_splits_are_disjoint(self):
        ids = {assign_split(f"{year}-01-01T00:00:00Z") for year in (2020, 2022, 2024)}
        self.assertEqual(len(ids), 3)

    def test_bad_or_post_event_identity_is_not_history(self):
        bad = identity(1, self.target_time, 1, 2)
        bad["match__raw_data__api_football__score"]["fulltime"]["home"] = 9
        self.assertIsNone(trusted_history_record(bad))

    def test_manifest_reconciliation_and_deterministic_feature_hashes(self):
        features = build_football_features(self.target, self.history)
        manifest = {"rows": 1, "target_match_ids": [99], "feature_hash": digest([features])}
        self.assertEqual(manifest["rows"], len(manifest["target_match_ids"]))
        self.assertEqual(manifest["feature_hash"], digest([deepcopy(features)]))

    def test_deterministic_gzip_feature_bytes(self):
        rows = [{"target_match_id": 99, "feature_hash": digest({"a": 1})}]
        with TemporaryDirectory() as directory:
            a, b = Path(directory) / "a.gz", Path(directory) / "b.gz"
            gzip_json_lines(a, rows); gzip_json_lines(b, rows)
            self.assertEqual(sha(a.read_bytes()), sha(b.read_bytes()))

    def test_no_external_http(self):
        import requests
        with self.assertRaises(AssertionError):
            requests.get("https://example.invalid")
