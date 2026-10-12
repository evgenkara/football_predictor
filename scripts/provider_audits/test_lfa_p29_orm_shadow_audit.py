"""Offline tests only: no Django imports, PostgreSQL connections, or HTTP."""
from __future__ import annotations

import copy
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import lfa_p29_orm_shadow_audit as p29


class P29Tests(unittest.TestCase):
    def fixture(self):
        records, snaps, outputs = {}, {}, {}
        for i in range(20):
            native_id = f"lfa-test-{i:02d}"
            payload = {"success": True, "data": {"match_id": native_id}}
            core = {f"{side}_{field}": 1 for side in ("home", "away")
                    for field in p29.CORE}
            if i >= 18:
                del core["away_possession"]
            stats = dict(core)
            stats.update({f"extra_{n}": n for n in range(10)})
            if i == 0:
                stats.update({"additional_1": 1, "additional_2": 2})
            if i < 8:
                stats.update({"home_xg": 1.1, "away_xg": 1.2})
            q = i == 8
            conflicts = {"xg": {"reason": "XG_ZERO_ZERO_PLACEHOLDER_POSSIBLE"}} if q else {}
            match_hint = 1506153 if q else 1507000 + i
            key = f"lfa:p19:{native_id}:test"
            rec = {
                "capability": "team_match_stats", "phase": "postmatch",
                "endpoint": "/api/v1/live_match_details", "request_key": key,
                "request_params": {"match_id": native_id, "lang": "en"},
                "external_match_id": native_id,
                "fetched_at_utc": "2026-10-10T12:00:00+00:00",
                "content_sha256": p29.p28.sha_bytes(p29.p28.json_bytes(payload)),
                "payload": payload, "collector_version": "research",
                "schema_version": "live_football_api_stats_shadow_v1",
                "semantic_status": "success",
                "metadata": {
                    "identity_gate": "VALID_RESEARCH_PAIR_NOT_SAFE",
                    "production_safe": False, "product_use": False, "model_use": False,
                    "recognized_stat_keys": sorted(stats), "conflict_keys": sorted(conflicts),
                    "xg_zero_pair_quarantine": q,
                    "canonical_id_research_hint": match_hint,
                }
            }
            snap = SimpleNamespace(**p29.p28.storage_fields(rec), fetch_run_id=None)
            records[key] = rec
            snaps[key] = snap
            outputs[native_id] = SimpleNamespace(stats=stats, conflicts=conflicts)
        return records, snaps, lambda p: outputs[p["data"]["match_id"]]

    def test_full_20_rows(self):
        recs, snaps, fn = self.fixture()
        counts, quarantined, coverage = p29.summarize_normalizer(recs, snaps, fn)
        self.assertEqual(counts, p29.EXPECTED)
        self.assertEqual(quarantined, [1506153])
        self.assertEqual(coverage["home_xg"], 8)

    def test_extra_snapshot_rejected(self):
        recs, snaps, fn = self.fixture()
        snaps["foreign"] = next(iter(snaps.values()))
        with self.assertRaisesRegex(p29.P29Error, "exactly 20"):
            p29.summarize_normalizer(recs, snaps, fn)

    def test_missing_or_altered_key_rejected(self):
        recs, snaps, fn = self.fixture()
        one = next(iter(snaps))
        snaps["wrong"] = snaps.pop(one)
        with self.assertRaisesRegex(p29.P29Error, "request_key set"):
            p29.summarize_normalizer(recs, snaps, fn)

    def test_payload_mutation_rejected(self):
        recs, snaps, fn = self.fixture()
        one = next(iter(snaps))
        snaps[one].payload = {"success": True, "data": {"match_id": "wrong"}}
        with self.assertRaisesRegex(p29.P29Error, "payload drift"):
            p29.summarize_normalizer(recs, snaps, fn)

    def test_bad_metadata_promotion_rejected(self):
        recs, snaps, fn = self.fixture()
        one = next(iter(snaps))
        snaps[one].metadata = dict(snaps[one].metadata, production_safe=True)
        with self.assertRaisesRegex(p29.P29Error, "metadata drift"):
            p29.summarize_normalizer(recs, snaps, fn)

    def test_bad_schema_version_rejected(self):
        recs, snaps, fn = self.fixture()
        one = next(iter(snaps))
        snaps[one].schema_version = "altered"
        with self.assertRaisesRegex(p29.P29Error, "schema_version drift"):
            p29.summarize_normalizer(recs, snaps, fn)

    def test_bad_fetched_time_rejected(self):
        recs, snaps, fn = self.fixture()
        one = next(iter(snaps))
        snaps[one].fetched_at = datetime(2026, 10, 9, tzinfo=timezone.utc)
        with self.assertRaisesRegex(p29.P29Error, "fetched_at drift"):
            p29.summarize_normalizer(recs, snaps, fn)

    def test_bad_stat_keys_rejected(self):
        recs, snaps, fn = self.fixture()
        one = next(iter(snaps))
        recs[one]["metadata"]["recognized_stat_keys"] = ["incorrect"]
        # Fix the db metadata too, as if someone altered the original research pack.
        snaps[one] = SimpleNamespace(**p29.p28.storage_fields(recs[one]), fetch_run_id=None)
        with self.assertRaisesRegex(p29.P29Error, "normalized stat keys drift"):
            p29.summarize_normalizer(recs, snaps, fn)

    def test_bad_xg_zero_pair_flag_rejected(self):
        recs, snaps, fn = self.fixture()
        key = next(k for k, rec in recs.items() if rec["metadata"]["xg_zero_pair_quarantine"])
        recs[key]["metadata"]["xg_zero_pair_quarantine"] = False
        snaps[key] = SimpleNamespace(**p29.p28.storage_fields(recs[key]), fetch_run_id=None)
        with self.assertRaisesRegex(p29.P29Error, "quarantine metadata mismatch"):
            p29.summarize_normalizer(recs, snaps, fn)

    def test_bad_full_counts_rejected(self):
        recs, snaps, fn = self.fixture()
        # Remove a noncore stat from the parser result, while matching the receipt key list
        one = next(iter(recs))
        out = fn(snaps[one].payload)
        out.stats.pop("extra_9")
        recs[one]["metadata"]["recognized_stat_keys"] = sorted(out.stats)
        snaps[one] = SimpleNamespace(**p29.p28.storage_fields(recs[one]), fetch_run_id=None)
        with self.assertRaisesRegex(p29.P29Error, "normalized count drift"):
            p29.summarize_normalizer(recs, snaps, fn)

    def test_mutated_hash_rejected(self):
        recs, snaps, fn = self.fixture()
        one = next(iter(snaps))
        snaps[one].content_sha256 = "0" * 64
        with self.assertRaisesRegex(p29.P29Error, "content_sha256 drift"):
            p29.summarize_normalizer(recs, snaps, fn)

    def test_invalid_quarantine_match_rejected(self):
        recs, snaps, fn = self.fixture()
        key = next(k for k, rec in recs.items() if rec["metadata"]["xg_zero_pair_quarantine"])
        recs[key]["metadata"]["canonical_id_research_hint"] = 100
        snaps[key] = SimpleNamespace(**p29.p28.storage_fields(recs[key]), fetch_run_id=None)
        with self.assertRaisesRegex(p29.P29Error, "unexpected research xG quarantine"):
            p29.summarize_normalizer(recs, snaps, fn)


if __name__ == "__main__":
    unittest.main()
