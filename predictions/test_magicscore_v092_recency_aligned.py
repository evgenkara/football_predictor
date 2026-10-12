"""Sample-universe reconstruction and aligned Recency A safeguards."""

import json
import tempfile
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from django.test import SimpleTestCase

from predictions.services.magicscore_v092.ablations import config_for, feature_schemas
from predictions.services.magicscore_v092.recency_aligned_training import build_aligned_samples
from predictions.services.magicscore_v092.predictor import MagicscoreV092Predictor, RECENCY_SHADOW_VERSION
from predictions.services.magicscore_v092.training import ARTIFACT_FILENAMES, check_output_dir
from predictions.services.magicscore_v092.training_universe_audit import _digest, audit_training_universe
from predictions.test_magicscore_v092 import BASE, statistics


class _Rows:
    def __init__(self, rows):
        self.rows = rows

    def values_list(self, *fields):
        return self

    def iterator(self, chunk_size):
        return iter(self.rows)


class AlignedUniverseTests(SimpleTestCase):
    def test_frozen_aligned_artifact_schema_hashes_and_immutability(self):
        artifact = Path(__file__).resolve().parents[1] / "artifacts/research/magicscore_v092_recency_aligned"
        predictor = MagicscoreV092Predictor(artifact, candidate="recency_aligned")
        self.assertEqual(predictor.manifest["model_version"], RECENCY_SHADOW_VERSION)
        self.assertEqual(predictor.manifest["training_sample_count"], 379227)
        self.assertEqual(predictor.manifest["training_universe"]["name"], "v091_aligned")
        with self.assertRaises(FileExistsError):
            check_output_dir(artifact)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            for name in ARTIFACT_FILENAMES:
                (path / name).symlink_to(artifact / name)
            manifest = json.loads((artifact / "manifest.json").read_text())
            manifest["features"]["direct"].pop()
            (path / "manifest.json").write_text(json.dumps(manifest))
            with self.assertRaisesRegex(ValueError, "schema"):
                MagicscoreV092Predictor(path, candidate="recency_aligned")
            manifest["features"]["direct"] = list(feature_schemas("recency_aligned")[0])
            manifest["sha256"]["direct_1x2.joblib"] = "0" * 64
            (path / "manifest.json").write_text(json.dumps(manifest))
            with self.assertRaisesRegex(ValueError, "SHA256"):
                MagicscoreV092Predictor(path, candidate="recency_aligned")

    def test_recency_aligned_schema_and_only_one_component(self):
        config = config_for("recency_aligned")
        self.assertTrue(config.use_recency_features)
        self.assertFalse(config.use_decayed_form)
        self.assertFalse(config.use_decayed_elo)
        self.assertFalse(config.use_decayed_attack_defense)
        self.assertEqual(feature_schemas("recency_aligned"), feature_schemas("recency"))

    def test_audit_separates_late_rows_and_same_kickoff_readiness(self):
        cutoff = BASE + timedelta(days=10)
        rows = [(100 + day, BASE + timedelta(days=day), 1, 2, BASE)
                for day in range(4)]
        rows += [(104, BASE + timedelta(days=4), 1, 2, BASE),
                 (105, BASE + timedelta(days=4), 1, 2, BASE),
                 (106, BASE + timedelta(days=5), 1, 2, cutoff + timedelta(days=1))]
        with tempfile.TemporaryDirectory() as tmp:
            manifest = Path(tmp) / "manifest.json"
            manifest.write_text(json.dumps({"fit_cutoff": cutoff.isoformat(),
                                            "training_sample_count": 1}))
            path = Path(tmp) / "audit.json"
            with patch("predictions.services.magicscore_v092.training_universe_audit.finished_statistics",
                       return_value=_Rows(rows)):
                report = audit_training_universe(cutoff, manifest, path)
            self.assertEqual(report["universes"]["fit_available_sequential"]["target_ids"], [105])
            self.assertEqual(report["universes"]["fit_available_grouped"]["count"], 0)
            self.assertEqual(report["universes"]["current_grouped"]["target_ids"], [106])
            self.assertEqual(report["comparison"]["only_in_v091"]["target_ids"], [105])
            self.assertEqual(report["comparison"]["only_in_original_a"]["target_ids"], [106])
            self.assertEqual(report["history_rows_created_after_fit"], 1)
            self.assertEqual(report["a_only_targets_created_after_fit"], 1)
            self.assertTrue(path.exists())
            with self.assertRaises(FileExistsError):
                audit_training_universe(cutoff, manifest, path)

    def test_aligned_builder_keeps_same_kickoff_target_without_leakage(self):
        cutoff = BASE + timedelta(days=10)
        rows = [statistics(day) for day in range(5)]
        extra = statistics(4, home_goals=9)
        extra.match.id = 105
        extra.match_id = 105
        rows.append(extra)
        audit = {"cutoff": cutoff.isoformat(), "frozen_v091_manifest_count": 1,
                 "universes": {"fit_available_sequential": {
                     "count": 1, "sha256": _digest({105}), "target_ids": [105]}},
                 "fit_order_effect": {"sequential_only": [105]}}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "audit.json"
            path.write_text(json.dumps(audit))
            with patch("predictions.services.magicscore_v092.recency_aligned_training.finished_statistics",
                       return_value=_Rows(rows)):
                samples, universe = build_aligned_samples(cutoff, path)
            self.assertEqual([sample.match_id for sample in samples], [105])
            self.assertEqual(universe["same_kickoff_partial_history_targets"], 1)
            direct, _ = feature_schemas("recency_aligned")
            goals_index = direct.index("home_goals_for")
            self.assertAlmostEqual(samples[0].direct_features[goals_index], 2.0)
