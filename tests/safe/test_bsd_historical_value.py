import gzip
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from scripts.provider_research.analyze_bsd_historical_value import (
    api_usefulness,
    causal_classification,
    compare_prior_xg_claim,
    filesystem_inventory,
    is_friendly,
    numeric,
    result_count,
    write_jsonl_gz,
    xg_evidence,
)


class XgEvidenceTests(unittest.TestCase):
    def test_expected_goals_is_actual_only_with_explicit_false_flag(self):
        payload = {
            "xg_estimated": False,
            "stats": {
                "home": {"expected_goals": 0.0},
                "away": {"expected_goals": 1.25},
            },
        }
        result = xg_evidence(payload)
        self.assertEqual(result["classification"], "actual_non_estimated")
        self.assertTrue(result["strict_actual_pair"])
        self.assertEqual(result["source_path"], "stats.*.expected_goals")

    def test_published_estimated_xg_is_not_counted_as_actual(self):
        payload = {
            "xg_estimated": True,
            "stats": {
                "home": {"expected_goals": 0.7},
                "away": {"expected_goals": 1.1},
            },
        }
        result = xg_evidence(payload)
        self.assertTrue(result["published_pair"])
        self.assertFalse(result["strict_actual_pair"])
        self.assertEqual(result["classification"], "estimated")

    def test_structured_actual_values_require_non_estimated_top_flag(self):
        payload = {
            "xg_estimated": False,
            "stats": {
                "home": {"xg": {"actual": 0.4}},
                "away": {"xg": {"actual": 0.8}},
            },
        }
        self.assertTrue(xg_evidence(payload)["strict_actual_pair"])
        payload["xg_estimated"] = True
        self.assertFalse(xg_evidence(payload)["strict_actual_pair"])

    def test_contradictory_flags_are_reported_and_rejected(self):
        result = xg_evidence({
            "xg_estimated": True,
            "stats": {
                "home": {"xg": {"actual": 0.4, "estimated": False}},
                "away": {"xg": {"actual": 0.8, "estimated": False}},
            },
        })
        self.assertTrue(result["contradictory_flags"])
        self.assertFalse(result["strict_actual_pair"])

    def test_prior_xg_claim_must_be_reproduced_from_immutable_receipt(self):
        with tempfile.TemporaryDirectory() as directory:
            prior_report = Path(directory) / "offline_replay.json"
            prior_report.write_text(json.dumps({
                "capabilities": {"team_match_stats": {
                    "external_match_id": "216373",
                    "actual_values": {"home_xg": 1.33, "away_xg": 1.41},
                }},
            }), encoding="utf-8")
            investigation = {
                "known_previous_sample_event_216373": [{
                    "home_value": 2.29,
                    "away_value": 2.01,
                    "strict_actual_pair": False,
                    "top_level_xg_estimated": True,
                    "home_xg": 2.29,
                    "away_xg": 2.01,
                }],
            }
            comparison = compare_prior_xg_claim(prior_report, investigation)
            self.assertFalse(comparison["claimed_values_reproduced"])
            self.assertIn("not reproducible", comparison["finding"])


class CausalTests(unittest.TestCase):
    def setUp(self):
        self.kickoff = datetime(2026, 1, 2, 12, tzinfo=timezone.utc)
        self.before = datetime(2026, 1, 2, 11, tzinfo=timezone.utc)
        self.after = datetime(2026, 1, 2, 15, tzinfo=timezone.utc)

    def test_only_pre_kickoff_lineup_is_direct_prematch(self):
        lineup = causal_classification(
            "lineups", kickoff=self.kickoff,
            fetched_at=self.before, useful=True,
        )
        stats = causal_classification(
            "statistics", kickoff=self.kickoff,
            fetched_at=self.before, useful=True,
        )
        self.assertTrue(lineup["direct_prematch_feature_eligible"])
        self.assertFalse(stats["direct_prematch_feature_eligible"])
        self.assertEqual(
            stats["causal_role"], "postmatch_history_for_later_fixtures"
        )

    def test_backfill_is_available_only_after_fetch(self):
        result = causal_classification(
            "events", kickoff=self.kickoff,
            fetched_at=self.after, useful=True,
        )
        self.assertEqual(
            result["available_for_predictions_after"],
            "2026-01-02T15:00:00Z",
        )
        self.assertTrue(result["historical_training_eligible"])


class ApiAndArtifactTests(unittest.TestCase):
    def test_api_usefulness_requires_real_results(self):
        result = api_usefulness({
            "api_statistics_status": "empty",
            "api_actual_xg_pair": False,
            "api_lineups_results": 0,
            "api_events_results": "2",
            "api_players_results": [1, 2, 3],
        })
        self.assertEqual(result, {
            "statistics": False,
            "xg": False,
            "lineups": False,
            "events": True,
            "player_stats": True,
        })

    def test_numeric_rejects_flags_and_structures(self):
        self.assertIsNone(numeric(True))
        self.assertIsNone(numeric({"actual": 1.2}))
        self.assertEqual(numeric("0%"), 0.0)
        self.assertEqual(result_count("4"), 4)
        self.assertTrue(is_friendly("Club Friendly Games"))
        self.assertTrue(is_friendly("Friendlies Clubs"))
        self.assertFalse(is_friendly("Premier League"))

    def test_compressed_output_is_deterministic_and_contains_no_secret(self):
        with tempfile.TemporaryDirectory() as directory:
            first = Path(directory) / "first.gz"
            second = Path(directory) / "second.gz"
            rows = [{"canonical_match_id": 1, "production_admitted": False}]
            write_jsonl_gz(first, rows)
            write_jsonl_gz(second, rows)
            self.assertEqual(first.read_bytes(), second.read_bytes())
            decoded = gzip.decompress(first.read_bytes()).decode()
            self.assertEqual(json.loads(decoded), rows[0])
            self.assertNotIn("authorization", decoded.casefold())

    def test_filesystem_inventory_deduplicates_database_mirrors(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            meta = root / "raw" / "bsd_football" / "one.json.meta.json"
            meta.parent.mkdir(parents=True)
            meta.write_text(json.dumps({
                "provider": "bsd_football",
                "capability": "statistics",
                "original_snapshot_id": 9,
                "content_sha256": "a" * 64,
            }), encoding="utf-8")
            result = filesystem_inventory([root])
            self.assertEqual(result["metadata_receipts"], 1)
            self.assertEqual(
                result["receipts_linked_to_database_snapshot"], 1
            )
            self.assertEqual(result["capabilities"], {"statistics": 1})


if __name__ == "__main__":
    unittest.main()
