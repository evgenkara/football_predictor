from __future__ import annotations

import json
import tempfile
from pathlib import Path

from django.core.management import call_command
from django.test import SimpleTestCase

from data_collector.beton_altenar.review_recovery import (
    INSPECTED_RECOVERIES,
    canonical_sha256,
)


class IdentityV11PolicyTests(SimpleTestCase):
    def test_inspected_recoveries_are_fixture_scoped_and_fixed(self):
        self.assertEqual(len(INSPECTED_RECOVERIES), 8)
        self.assertEqual(len(set(INSPECTED_RECOVERIES.values())), 8)

    def test_canonical_hash_ignores_dictionary_insertion_order(self):
        self.assertEqual(canonical_sha256({"a": 1, "b": 2}), canonical_sha256({"b": 2, "a": 1}))

    def test_offline_bundle_reproduces_expected_recovery(self):
        with tempfile.TemporaryDirectory() as directory:
            call_command("audit_beton_identity_v1_1", output_dir=directory, verbosity=0)
            root = Path(directory)
            phase0 = json.loads((root / "phase0_reproduction.json").read_text())
            cohort = json.loads((root / "review_cohort_2026_10_01.json").read_text())
            recovered = json.loads((root / "recovered_safe.json").read_text())
            final = json.loads((root / "final_report.json").read_text())
            collisions = json.loads((root / "normalization_collision_audit.json").read_text())

        self.assertTrue(phase0["baseline_exact"])
        self.assertEqual(cohort["event_count"], 96)
        self.assertEqual(recovered["recovered_count"], 8)
        self.assertTrue(all(
            row["mapping_scope"] == "FIXTURE_SCOPED_ONLY"
            and row["global_team_mapping_promoted"] is False
            and row["inspection_status"] == "PASS"
            for row in recovered["rows"]
        ))
        self.assertEqual(final["v1_1_states"], {
            "SAFE": 65,
            "REVIEW": 88,
            "AMBIGUOUS": 0,
            "UNMATCHED": 4,
            "STRUCTURAL_MISMATCH": 1,
        })
        self.assertEqual(collisions["new_generic_normalization_rules"], [])
        self.assertEqual(final["decision"], "READY_FOR_M10_V2_WITH_LIMITATIONS")
