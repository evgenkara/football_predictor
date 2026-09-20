"""Isolation and immutable-artifact checks for A/B/C/D research candidates."""

import json
import tempfile
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import numpy as np
from django.test import SimpleTestCase

from football.services.elo import EloTracker as LegacyElo
from predictions.services.magicscore_v091.attack_defense import AttackDefenseState as LegacyAD
from predictions.services.magicscore_v091.features import DIRECT_FEATURES as BASE_DIRECT
from predictions.services.magicscore_v091.features import SOS_FEATURES as BASE_SOS
from predictions.services.magicscore_v092.ablations import (
    ABLATION_NAMES, CANDIDATES, config_for, feature_schemas,
)
from predictions.services.magicscore_v092.ablation_training import build_ablation_samples
from predictions.services.magicscore_v092.ablation_benchmark import _classify, EXPOSED_LABEL
from predictions.services.magicscore_v092.attack_defense import AttackDefenseState
from predictions.services.magicscore_v092.features import FeatureState, TrainingSample
from predictions.services.magicscore_v092.predictor import MagicscoreV092Predictor
from predictions.services.magicscore_v092.training import fit_samples_and_save
from predictions.test_magicscore_v092 import BASE, statistics


class AblationIsolationTests(SimpleTestCase):
    def test_selection_gate_uses_development_day_stability(self):
        self.assertIn("NOT VALID FOR MODEL SELECTION", EXPOSED_LABEL)
        base = {"n": 700, "multiclass_logloss": 1.0, "multiclass_brier": 0.60,
                "ha": {"auc": 0.70}}
        candidate = {"n": 700, "multiclass_logloss": 0.99, "multiclass_brier": 0.59,
                     "ha": {"auc": 0.70}, "recency_broad": {">90d": {"n": 60}}}
        days = {
            "2026-09-15": {"v091": {"n": 200, "multiclass_logloss": 1.0},
                           "recency": {"n": 200, "multiclass_logloss": 0.95}},
            "2026-09-16": {"v091": {"n": 200, "multiclass_logloss": 1.0},
                           "recency": {"n": 200, "multiclass_logloss": 1.01}},
            "2026-09-17": {"v091": {"n": 300, "multiclass_logloss": 1.0},
                           "recency": {"n": 300, "multiclass_logloss": 1.01}},
        }
        self.assertEqual(_classify({"v091": base, "recency": candidate}, days, "recency"), "NEUTRAL")
        days["2026-09-16"]["recency"]["multiclass_logloss"] = 0.99
        self.assertEqual(_classify({"v091": base, "recency": candidate}, days, "recency"), "HELPFUL")

    def test_exactly_one_flag_and_deterministic_feature_schemas(self):
        for name in ABLATION_NAMES:
            config = config_for(name)
            self.assertEqual(sum((config.use_recency_features, config.use_decayed_form,
                                  config.use_decayed_elo, config.use_decayed_attack_defense)), 1)
            direct, sos = feature_schemas(name)
            self.assertEqual(len(direct), len(set(direct)))
            self.assertEqual(len(sos), len(set(sos)))
            self.assertEqual(sos[:len(direct)], direct)
        self.assertEqual(feature_schemas("elo-decay"), (BASE_DIRECT, BASE_SOS))
        self.assertEqual(feature_schemas("ad-decay"), (BASE_DIRECT, BASE_SOS))
        self.assertIn("home_days_since_last_match", feature_schemas("recency")[0])
        self.assertNotIn("home_goals_for_decay", feature_schemas("recency")[0])
        self.assertIn("home_goals_for_decay", feature_schemas("form-decay")[0])
        self.assertNotIn("home_days_since_last_match", feature_schemas("form-decay")[0])
        with patch.dict(CANDIDATES, {"recency": CANDIDATES["combined"]}):
            with self.assertRaisesRegex(ValueError, "exactly one"):
                config_for("recency")

    def test_a_recency_moves_without_decay_or_ordinary_form_change(self):
        state = FeatureState(elo_decay=False)
        for day in (0, 5, 10, 20, 40):
            state.update(statistics(day, home_goals=day // 10))
        earlier = state.build(1, 2, BASE + timedelta(days=45))
        later = state.build(1, 2, BASE + timedelta(days=75))
        self.assertEqual(later["home_days_since_last_match"] - earlier["home_days_since_last_match"], 30)
        self.assertEqual(later["home_goals_for"], earlier["home_goals_for"])
        self.assertEqual(later["home_elo"], earlier["home_elo"])
        ad = AttackDefenseState(decay_enabled=False)
        ad.update(1, 2, 1, 2, 1, BASE)
        self.assertEqual(ad.effective(1, BASE + timedelta(days=45)),
                         ad.effective(1, BASE + timedelta(days=365)))

    def test_b_relative_form_decay_only_and_legacy_elo_ad_parity(self):
        state = FeatureState(elo_decay=False)
        history = []
        for day, goals in ((0, 5), (10, 4), (20, 3), (30, 2), (40, 0)):
            row = statistics(day, home_goals=goals)
            history.append(row)
            state.update(row)
        at_45 = state.build(1, 2, BASE + timedelta(days=45))
        at_75 = state.build(1, 2, BASE + timedelta(days=75))
        self.assertLess(at_45["home_goals_for_decay"], at_45["home_goals_for"])
        # Normalized exponential weights are invariant to shifting every age equally.
        self.assertAlmostEqual(at_45["home_goals_for_decay"], at_75["home_goals_for_decay"])
        self.assertEqual(at_45["home_elo"], at_75["home_elo"])
        legacy = LegacyElo(base_rating=1500, k_factor=20, home_advantage=60)
        for row in history:
            legacy.update(row.match)
        self.assertAlmostEqual(state.elo.rating(1, BASE + timedelta(days=75)), legacy.rating(1))
        old_ad, new_ad = LegacyAD(), AttackDefenseState(decay_enabled=False)
        for day in (0, 10):
            old_ad.update(1, 2, 1, 2, 1)
            new_ad.update(1, 2, 1, 2, 1, BASE + timedelta(days=day))
        self.assertEqual(old_ad.expected_goals(1, 2, 1),
                         new_ad.expected_goals(1, 2, 1, BASE + timedelta(days=200)))

    def test_c_changes_only_elo_and_d_changes_only_ad(self):
        ordinary = FeatureState(elo_decay=False)
        decayed = FeatureState(elo_decay=True)
        for day in (0, 10, 20, 30, 40):
            row = statistics(day, home_goals=5)
            ordinary.update(row)
            decayed.update(row)
        as_of = BASE + timedelta(days=220)
        a = ordinary.build(1, 2, as_of)
        c = decayed.build(1, 2, as_of)
        self.assertEqual(a["home_goals_for"], c["home_goals_for"])
        self.assertEqual(a["home_shots_for"], c["home_shots_for"])
        self.assertNotEqual(a["home_elo"], c["home_elo"])
        plain_ad, decayed_ad = AttackDefenseState(decay_enabled=False), AttackDefenseState(decay_enabled=True)
        for state in (plain_ad, decayed_ad):
            state.update(1, 2, 1, 4, 0, BASE)
        self.assertNotEqual(plain_ad.expected_goals(1, 2, 1, as_of),
                            decayed_ad.expected_goals(1, 2, 1, as_of))
        self.assertEqual(feature_schemas("ad-decay"), (BASE_DIRECT, BASE_SOS))

    def test_shared_chronology_has_identical_target_ids(self):
        rows = [statistics(day) for day in (0, 10, 20, 30, 40, 50, 60)]
        class Query:
            def iterator(self, chunk_size):
                return iter(rows)
        with patch("predictions.services.magicscore_v092.ablation_training.finished_statistics", return_value=Query()) as query:
            samples = build_ablation_samples(BASE + timedelta(days=70))
        query.assert_called_once()
        ids = {name: [row.match_id for row in values] for name, values in samples.items()}
        self.assertEqual(len({tuple(value) for value in ids.values()}), 1)
        self.assertEqual(len(ids["recency"]), 2)

    def test_artifact_rejects_wrong_config_schema_hash_and_overwrite(self):
        direct, sos = feature_schemas("recency")
        samples = []
        for index in range(120):
            outcome = index % 3
            d = tuple(float((index + j) % 7) for j in range(len(direct)))
            s = d + tuple(float(index % 5) for _ in range(len(sos) - len(direct)))
            samples.append(TrainingSample(index, BASE, 1 + int(outcome == 0),
                int(outcome == 2), outcome, d, s))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "recency"
            fit_samples_and_save(BASE + timedelta(days=1), path, samples,
                                 direct, sos, candidate_config=config_for("recency"))
            MagicscoreV092Predictor(path, candidate="recency")
            with self.assertRaisesRegex(ValueError, "configuration"):
                MagicscoreV092Predictor(path, candidate="form-decay")
            with self.assertRaises(FileExistsError):
                fit_samples_and_save(BASE + timedelta(days=1), path, samples,
                                     direct, sos, candidate_config=config_for("recency"))
            manifest_path = path / "manifest.json"
            manifest = json.loads(manifest_path.read_text())
            manifest["features"]["direct"].pop()
            manifest_path.write_text(json.dumps(manifest))
            with self.assertRaisesRegex(ValueError, "schema"):
                MagicscoreV092Predictor(path, candidate="recency")
            manifest["features"]["direct"] = list(direct)
            manifest_path.write_text(json.dumps(manifest))
            (path / "direct_1x2.joblib").write_bytes(b"tampered")
            with self.assertRaisesRegex(ValueError, "SHA256"):
                MagicscoreV092Predictor(path, candidate="recency")
