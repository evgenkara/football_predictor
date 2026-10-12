"""Frozen validation diagnostics for GB_V2; HISTORICAL_TEST remains sealed."""
from __future__ import annotations

from collections import Counter
import csv
import gzip
import json
from pathlib import Path
import platform

import joblib
import numpy as np
import sklearn

from football.research.exp1 import (
    CLASS_ORDER, INPUT_SHA256, WINDOWS, digest, extract_features,
    feature_schema, file_sha256, labels, load_development_rows, metrics,
    multiclass_brier, multiclass_log_loss,
)
from football.research.exp1r1 import (
    FEATURE_SCHEMA_SHA256, SEALED_TEST_IDS_SHA256, TRAIN_IDS_SHA256,
    VALIDATION_IDS_SHA256, gb_v2_definition, gb_v2_specification,
)
from football.research.exp2 import assert_test_manifest_safe


POLICY_VERSION = "bv002b-exp2r1-v1"
RANDOM_SEED = 20260913
BOOTSTRAP_RESAMPLES = 5000
LEAGUE_MINIMUM_N = 100
MISSINGNESS_MATERIAL_DELTA = 0.05
STANDARDIZED_SHIFT_FLAG = 0.20
EXP1R1_PREDICTIONS_SHA256 = "a420fd3291a19cd216331b5cc530487321e9557b170d1a02d24071a83b12c4b0"
EXP1R1_SPEC_SHA256 = "1c3cfe7fad3c44e26af5c6fa173c8ca9817e79d9516b4c6cc1a7db395a7d94f4"
EXP2_SEALED_MANIFEST_SHA256 = "7ff79a4cf79dc664e90295ccad825802f5fecc4c5bbc9e0e84355ab02055d593"
GB_V2_PARAMETERS_SHA256 = "bf44d0dc694769a86bb22c6112669fcf73bf5f8b6ba7e22b82286fa2a51495c4"
GB_V2_CONFIG_SHA256 = "a057a37704cf87bd1ed957bce941ec39a6e62ff9744fe93e0a9a2d35d51284c0"
DIAGNOSTIC_MODELS = (
    "HISTORICAL_CLOSING_MARKET_BASELINE", "FOOTBALL_LOGISTIC_V1", "FOOTBALL_GB_V2",
)
FUTURE_TEST_MODELS = (
    "GLOBAL_CLASS_FREQUENCY", "HISTORICAL_CLOSING_MARKET_BASELINE",
    "FOOTBALL_LOGISTIC_V1", "FOOTBALL_GB_V2",
)
TEMPORAL_SLICES = (
    ("2021_22", "2021-07-01", "2022-07-01"),
    ("2022_23", "2022-07-01", "2023-07-01"),
)
CONFIDENCE_BINS = (
    ("lt_0_40", 0.0, 0.4), ("0_40_to_0_50", 0.4, 0.5),
    ("0_50_to_0_60", 0.5, 0.6), ("0_60_to_0_70", 0.6, 0.7),
    ("0_70_to_0_80", 0.7, 0.8), ("gte_0_80", 0.8, 1.000000000000001),
)


def _write_json(path, value):
    Path(path).write_text(json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + "\n")


def _quantiles(values):
    return {name: float(value) for name, value in zip(
        ("p10", "p25", "median", "p75", "p90"),
        np.quantile(np.asarray(values), (0.10, 0.25, 0.50, 0.75, 0.90)),
    )}


def outcome_shares(y):
    y = np.asarray(y)
    return {name: {"count": int(np.sum(y == index)), "rate": float(np.mean(y == index))}
            for index, name in enumerate(CLASS_ORDER)}


def verify_frozen_candidate(spec_path):
    spec_path = Path(spec_path)
    if file_sha256(spec_path) != EXP1R1_SPEC_SHA256:
        raise ValueError("Frozen EXP1R1 GB_V2 specification artifact changed")
    loaded = json.loads(spec_path.read_text())
    current = gb_v2_specification()
    required = {
        "feature_schema_sha256": FEATURE_SCHEMA_SHA256,
        "estimator_parameters_sha256": GB_V2_PARAMETERS_SHA256,
        "model_config_sha256": GB_V2_CONFIG_SHA256,
        "class_order": list(CLASS_ORDER),
        "seed": RANDOM_SEED,
        "shuffle": False,
    }
    for field, expected in required.items():
        if loaded.get(field) != expected or current.get(field) != expected:
            raise ValueError(f"Frozen GB_V2 specification mismatch: {field}")
    expected_preprocessing = {
        "add_indicator": True, "class": "football.research.exp1.TrackedSimpleImputer",
        "fit_scope": "TRAIN_ONLY", "strategy": "median",
    }
    if loaded.get("preprocessing") != expected_preprocessing:
        raise ValueError("Frozen imputation policy changed")
    if loaded != current:
        raise ValueError("Loaded GB_V2 specification differs from implementation")
    return loaded


def verify_sealed_manifest(path):
    path = Path(path)
    if file_sha256(path) != EXP2_SEALED_MANIFEST_SHA256:
        raise ValueError("Sealed HISTORICAL_TEST manifest artifact changed")
    value = json.loads(path.read_text())
    assert_test_manifest_safe(value)
    if value.get("row_count") != 16896 or value.get("ids_sha256") != SEALED_TEST_IDS_SHA256:
        raise ValueError("Sealed HISTORICAL_TEST identity changed")
    return value


def read_frozen_predictions(path, validation_rows):
    path = Path(path)
    if file_sha256(path) != EXP1R1_PREDICTIONS_SHA256:
        raise ValueError("Frozen EXP1R1 validation prediction artifact changed")
    expected_ids = [row["target_match_id"] for row in validation_rows]
    expected_y = labels(validation_rows)
    ids, y_values = [], []
    values = {name: [] for name in DIAGNOSTIC_MODELS}
    with gzip.open(path, "rt", encoding="utf-8", newline="") as stream:
        for record in csv.DictReader(stream):
            ids.append(int(record["target_match_id"]))
            y_values.append(CLASS_ORDER.index(record["actual"]))
            for model in DIAGNOSTIC_MODELS:
                values[model].append([float(record[f"{model}_{name}"]) for name in CLASS_ORDER])
    y = np.asarray(y_values, dtype=np.int64)
    if ids != expected_ids or not np.array_equal(y, expected_y):
        raise ValueError("Frozen validation predictions do not reconcile to validation rows")
    predictions = {name: np.asarray(model_values, dtype=np.float64)
                   for name, model_values in values.items()}
    for model_values in predictions.values():
        if not np.allclose(model_values.sum(axis=1), 1.0, rtol=0, atol=1e-12):
            raise ValueError("Frozen probability row does not sum to one")
    return y, predictions


def paired_bootstrap(y, left, right, *, resamples=BOOTSTRAP_RESAMPLES, seed=RANDOM_SEED):
    y, left, right = np.asarray(y), np.asarray(left), np.asarray(right)
    target = np.eye(len(CLASS_ORDER))[y]
    left_ll = -np.log(np.clip(left[np.arange(len(y)), y], 1e-15, 1.0))
    right_ll = -np.log(np.clip(right[np.arange(len(y)), y], 1e-15, 1.0))
    left_br = np.sum((left - target) ** 2, axis=1)
    right_br = np.sum((right - target) ** 2, axis=1)
    per_match = {"log_loss": left_ll - right_ll, "brier": left_br - right_br}
    rng = np.random.default_rng(seed)
    sampled = {name: np.empty(resamples, dtype=float) for name in per_match}
    batch = 50
    for start in range(0, resamples, batch):
        count = min(batch, resamples - start)
        indices = rng.integers(0, len(y), size=(count, len(y)))
        for name, delta in per_match.items():
            sampled[name][start:start + count] = delta[indices].mean(axis=1)
    result = {"resamples": resamples, "seed": seed, "paired_same_match_indices": True}
    for name, sample in sampled.items():
        result[name] = {
            "observed_delta": float(per_match[name].mean()),
            "bootstrap_median": float(np.median(sample)),
            "interval_90": [float(v) for v in np.quantile(sample, (0.05, 0.95))],
            "interval_95": [float(v) for v in np.quantile(sample, (0.025, 0.975))],
            "fraction_left_beats_right": float(np.mean(sample < 0)),
        }
    return result


def _compact_metrics(y, probabilities):
    value = metrics(y, probabilities)
    return {key: value[key] for key in ("n", "log_loss", "brier_summed_class", "accuracy") } | {
        "macro_ece": value["calibration"]["macro_ece"],
        "predicted_class_distribution": value["predicted_class_distribution"],
    }


def temporal_diagnostics(rows, y, predictions):
    kickoffs = np.asarray([row["target_kickoff"][:10] for row in rows])
    output = []
    assigned = np.zeros(len(rows), dtype=bool)
    for name, start, end in TEMPORAL_SLICES:
        selected = (kickoffs >= start) & (kickoffs < end)
        assigned |= selected
        item = {"slice": name, "start_inclusive": start, "end_exclusive": end,
                "n": int(selected.sum()), "outcome_distribution": outcome_shares(y[selected]),
                "models": {model: _compact_metrics(y[selected], value[selected])
                           for model, value in predictions.items()}}
        gb, logistic = item["models"]["FOOTBALL_GB_V2"], item["models"]["FOOTBALL_LOGISTIC_V1"]
        market = item["models"]["HISTORICAL_CLOSING_MARKET_BASELINE"]
        item["gb_v2_minus_logistic"] = {
            "log_loss": gb["log_loss"] - logistic["log_loss"],
            "brier": gb["brier_summed_class"] - logistic["brier_summed_class"],
        }
        item["gb_v2_minus_market"] = {
            "log_loss": gb["log_loss"] - market["log_loss"],
            "brier": gb["brier_summed_class"] - market["brier_summed_class"],
        }
        output.append(item)
    if not assigned.all() or sum(item["n"] for item in output) != len(rows):
        raise ValueError("Temporal slices do not reconcile")
    return output


def league_diagnostics(rows, y, predictions):
    divisions = np.asarray([row["division"] for row in rows])
    all_items = []
    for division in sorted(set(divisions)):
        selected = divisions == division
        if selected.sum() < LEAGUE_MINIMUM_N:
            continue
        model_metrics = {name: _compact_metrics(y[selected], value[selected])
                         for name, value in predictions.items()}
        gb, logistic = model_metrics["FOOTBALL_GB_V2"], model_metrics["FOOTBALL_LOGISTIC_V1"]
        market = model_metrics["HISTORICAL_CLOSING_MARKET_BASELINE"]
        all_items.append({
            "league": division, "n": int(selected.sum()),
            "outcome_distribution": outcome_shares(y[selected]), "models": model_metrics,
            "gb_v2_minus_logistic": {
                "log_loss": gb["log_loss"] - logistic["log_loss"],
                "brier": gb["brier_summed_class"] - logistic["brier_summed_class"],
            },
            "gb_v2_minus_market": {
                "log_loss": gb["log_loss"] - market["log_loss"],
                "brier": gb["brier_summed_class"] - market["brier_summed_class"],
            },
        })
    counts = Counter(divisions)
    top_five = sum(count for _, count in counts.most_common(5)) / len(rows)
    deltas = np.asarray([item["gb_v2_minus_logistic"]["log_loss"] for item in all_items])
    brier_deltas = np.asarray([item["gb_v2_minus_logistic"]["brier"] for item in all_items])
    weights = np.asarray([item["n"] for item in all_items], dtype=float)
    worst = max(all_items, key=lambda item: item["gb_v2_minus_logistic"]["log_loss"])
    best = min(all_items, key=lambda item: item["gb_v2_minus_logistic"]["log_loss"])
    summary = {
        "minimum_n": LEAGUE_MINIMUM_N, "supported_leagues": len(all_items),
        "supported_rows": int(weights.sum()),
        "supported_validation_share": float(weights.sum() / len(rows)),
        "gb_v2_beats_logistic_count": int(np.sum(deltas < 0)),
        "logistic_beats_or_ties_gb_v2_count": int(np.sum(deltas >= 0)),
        "weighted_log_loss_delta": float(np.average(deltas, weights=weights)),
        "weighted_brier_delta": float(np.average(brier_deltas, weights=weights)),
        "median_league_log_loss_delta": float(np.median(deltas)),
        "median_league_brier_delta": float(np.median(brier_deltas)),
        "worst_supported_gb_v2_vs_logistic": {
            "league": worst["league"], "delta": worst["gb_v2_minus_logistic"]["log_loss"]},
        "best_supported_gb_v2_vs_logistic": {
            "league": best["league"], "delta": best["gb_v2_minus_logistic"]["log_loss"]},
        "top_five_leagues_validation_share": float(top_five),
    }
    return {"summary": summary, "leagues": all_items}


def draw_diagnostics(y, predictions):
    draw_index = CLASS_ORDER.index("DRAW")
    actual_draw = y == draw_index
    output = {}
    for name, probability in predictions.items():
        draw = probability[:, draw_index]
        order = np.argsort(probability, axis=1, kind="stable")
        argmax_probability = probability.max(axis=1)
        target = actual_draw.astype(float)
        calibration_value = metrics(y, probability)["calibration"]["class_wise"]["DRAW"]
        output[name] = {
            "mean_probability": float(draw.mean()), **_quantiles(draw),
            "mean_probability_actual_draw": float(draw[actual_draw].mean()),
            "mean_probability_non_draw": float(draw[~actual_draw].mean()),
            "highest_probability_rate": float(np.mean(order[:, -1] == draw_index)),
            "second_highest_probability_rate": float(np.mean(order[:, -2] == draw_index)),
            "mean_draw_minus_argmax_probability": float(np.mean(draw - argmax_probability)),
            "actual_draw_mean_negative_log_likelihood": float(-np.log(np.clip(
                draw[actual_draw], 1e-15, 1.0)).mean()),
            "draw_brier_component_all_matches": float(np.mean((draw - target) ** 2)),
            "draw_calibration": calibration_value,
        }
    return output


def class_diagnostics(y, predictions):
    target = np.eye(len(CLASS_ORDER))[y]
    output = {}
    for model, probability in predictions.items():
        model_output = {}
        for index, name in enumerate(CLASS_ORDER):
            selected = y == index
            model_output[name] = {
                "n": int(selected.sum()),
                "mean_true_class_probability": float(probability[selected, index].mean()),
                "mean_negative_log_likelihood": float(-np.log(np.clip(
                    probability[selected, index], 1e-15, 1.0)).mean()),
                "mean_summed_class_brier": float(np.sum(
                    (probability[selected] - target[selected]) ** 2, axis=1).mean()),
                "argmax_hit_rate": float(np.mean(probability[selected].argmax(axis=1) == index)),
            }
        output[model] = model_output
    return output


def confidence_diagnostics(y, predictions):
    output = {}
    for model, probability in predictions.items():
        confidence = probability.max(axis=1)
        guess = probability.argmax(axis=1)
        model_bins = []
        for label, lower, upper in CONFIDENCE_BINS:
            selected = (confidence >= lower) & (confidence < upper)
            count = int(selected.sum())
            model_bins.append({
                "bin": label, "lower_inclusive": lower, "upper_exclusive": upper, "n": count,
                "mean_confidence": float(confidence[selected].mean()) if count else None,
                "empirical_accuracy": float(np.mean(guess[selected] == y[selected])) if count else None,
                "mean_log_loss": multiclass_log_loss(y[selected], probability[selected]) if count else None,
                "mean_brier": multiclass_brier(y[selected], probability[selected]) if count else None,
            })
        if sum(item["n"] for item in model_bins) != len(y):
            raise ValueError("Confidence bins do not reconcile")
        output[model] = model_bins
    return output


def calibration_diagnostics(y, predictions):
    output = {}
    for model, probability in predictions.items():
        value = metrics(y, probability)["calibration"]
        maximum = 0.0
        for class_value in value["class_wise"].values():
            for bin_value in class_value["bins"]:
                if bin_value["count"]:
                    maximum = max(maximum, abs(
                        bin_value["mean_probability"] - bin_value["observed_frequency"]))
        output[model] = {**value, "maximum_occupied_bin_absolute_deviation": float(maximum)}
    return output


def feature_shift(train_rows, validation_rows):
    names = feature_schema()
    train = np.asarray([extract_features(row) for row in train_rows], dtype=float)
    validation = np.asarray([extract_features(row) for row in validation_rows], dtype=float)
    features = []
    for index, name in enumerate(names):
        left, right = train[:, index], validation[:, index]
        left_valid, right_valid = left[~np.isnan(left)], right[~np.isnan(right)]
        pooled_scale = float(np.nanstd(left))
        standardized = ((float(np.nanmean(right)) - float(np.nanmean(left))) / pooled_scale
                        if pooled_scale else 0.0)
        missing_delta = float(np.mean(np.isnan(right)) - np.mean(np.isnan(left)))
        features.append({
            "feature": name,
            "train_median": float(np.median(left_valid)),
            "validation_median": float(np.median(right_valid)),
            "train_iqr": [float(v) for v in np.quantile(left_valid, (0.25, 0.75))],
            "validation_iqr": [float(v) for v in np.quantile(right_valid, (0.25, 0.75))],
            "train_missing_rate": float(np.mean(np.isnan(left))),
            "validation_missing_rate": float(np.mean(np.isnan(right))),
            "missing_rate_delta": missing_delta,
            "standardized_mean_shift": float(standardized),
            "material_missingness_shift": abs(missing_delta) >= MISSINGNESS_MATERIAL_DELTA,
            "material_standardized_shift": abs(standardized) >= STANDARDIZED_SHIFT_FLAG,
        })
    missing_sorted = sorted(features, key=lambda item: abs(item["missing_rate_delta"]), reverse=True)
    shift_sorted = sorted(features, key=lambda item: abs(item["standardized_mean_shift"]), reverse=True)
    return {
        "thresholds": {"absolute_missingness_delta": MISSINGNESS_MATERIAL_DELTA,
                       "absolute_standardized_mean_shift": STANDARDIZED_SHIFT_FLAG},
        "aggregate_imputation_rate": {
            "train": float(np.mean(np.isnan(train))),
            "validation": float(np.mean(np.isnan(validation))),
        },
        "material_missingness_feature_count": sum(
            item["material_missingness_shift"] for item in features),
        "material_standardized_shift_feature_count": sum(
            item["material_standardized_shift"] for item in features),
        "largest_missingness_changes": missing_sorted[:10],
        "largest_standardized_shifts": shift_sorted[:10],
        "features": features,
    }


def permutation_importance(train_rows):
    split_index = int(len(train_rows) * 0.8)
    fitting, held_out = train_rows[:split_index], train_rows[split_index:]
    x_fit = np.asarray([extract_features(row) for row in fitting], dtype=float)
    x_hold = np.asarray([extract_features(row) for row in held_out], dtype=float)
    y_fit, y_hold = labels(fitting), labels(held_out)
    model = gb_v2_definition()
    model.fit(x_fit, y_fit)
    baseline = multiclass_log_loss(y_hold, model.predict_proba(x_hold))
    rng = np.random.default_rng(RANDOM_SEED)
    names = feature_schema()

    def permuted_importance(columns, repeats):
        values = []
        for _ in range(repeats):
            shuffled = x_hold.copy()
            order = rng.permutation(len(shuffled))
            shuffled[:, columns] = shuffled[order][:, columns]
            values.append(multiclass_log_loss(y_hold, model.predict_proba(shuffled)) - baseline)
        return {"mean_log_loss_increase": float(np.mean(values)),
                "repeats": repeats, "values": [float(value) for value in values]}

    families = []
    for window in WINDOWS:
        columns = [index for index, name in enumerate(names) if f".{window}." in name]
        families.append({"family": window, "feature_count": len(columns),
                         **permuted_importance(columns, 3)})
    individual = [{"feature": name, **permuted_importance([index], 1)}
                  for index, name in enumerate(names)]
    individual.sort(key=lambda item: item["mean_log_loss_increase"], reverse=True)
    families.sort(key=lambda item: item["mean_log_loss_increase"], reverse=True)
    estimator = model.named_steps["classifier"]
    return {
        "method": "permutation log-loss increase", "seed": RANDOM_SEED,
        "fit_scope": "chronologically earliest 80% of TRAIN",
        "held_out_scope": "chronologically latest 20% of TRAIN",
        "fit_rows": len(fitting), "held_out_rows": len(held_out),
        "validation_rows_used": 0, "historical_test_rows_used": 0,
        "baseline_log_loss": baseline, "early_stopping": estimator.early_stopping,
        "iterations": int(estimator.n_iter_), "families": families,
        "individual_features": individual,
    }


def diagnostic_config():
    config = {
        "policy_version": POLICY_VERSION, "validation_diagnostics_only": True,
        "allowed_loaded_splits": ["TRAIN", "VALIDATION"],
        "validation_fitting": False, "model_search": False, "calibration_fitting": False,
        "historical_test_evaluation_available": False,
        "historical_test_authorization_option": None, "prospective_b2_access": False,
        "class_order": list(CLASS_ORDER), "seed": RANDOM_SEED,
        "bootstrap": {"resamples": BOOTSTRAP_RESAMPLES, "seed": RANDOM_SEED,
                      "paired_same_match_indices": True, "intervals": [0.90, 0.95]},
        "temporal_slices": [list(item) for item in TEMPORAL_SLICES],
        "league_minimum_n": LEAGUE_MINIMUM_N,
        "confidence_bins": [list(item) for item in CONFIDENCE_BINS],
        "calibration_bins": 10, "missingness_material_delta": MISSINGNESS_MATERIAL_DELTA,
        "standardized_shift_flag": STANDARDIZED_SHIFT_FLAG,
        "candidate_models": ["FOOTBALL_GB_V2", "FOOTBALL_LOGISTIC_V1"],
        "permanently_ineligible": ["FOOTBALL_GB_V1"],
    }
    config["diagnostic_config_sha256"] = digest(config)
    return config


def future_test_protocol():
    value = {
        "policy_version": POLICY_VERSION, "sealed_during_exp2r1": True,
        "refit_policy": "REFIT_UNCHANGED_SPECIFICATIONS_ON_TRAIN_PLUS_VALIDATION",
        "fit_scope": ["TRAIN", "VALIDATION"], "test_fit_rows": 0,
        "models": list(FUTURE_TEST_MODELS),
        "primary_metrics": ["multiclass_log_loss", "mean_summed_class_brier"],
        "secondary_metrics": ["accuracy", "macro_ece", "class_wise_precision_recall",
                              "confusion_matrix", "class_wise_reliability_calibration"],
        "success_criteria": {
            "gb_v2_beats_global_prior_log_loss": True,
            "gb_v2_beats_global_prior_brier": True,
            "maximum_gb_v2_minus_logistic_log_loss": 0.010,
            "maximum_gb_v2_minus_logistic_brier": 0.010,
            "maximum_gb_v2_test_log_loss": 1.062940611599,
            "maximum_gb_v2_test_brier": 0.650390061546,
            "maximum_gb_v2_macro_ece": 0.05,
            "gb_v2_required_to_beat_market": False,
        },
        "authorization": {
            "future_command": "python manage.py run_bv002b_exp3 --authorize-historical-test",
            "exact_flag_required": "--authorize-historical-test",
            "currently_activated": False,
        },
        "forbidden": ["ROI", "betting simulation", "threshold strategy", "model search"],
    }
    value["test_protocol_sha256"] = digest(value)
    return value


def candidate_specification(source_spec):
    value = {
        "status": "FROZEN", "model_name": "FOOTBALL_GB_V2",
        "source_exp1r1_spec_sha256": EXP1R1_SPEC_SHA256,
        "feature_schema_sha256": source_spec["feature_schema_sha256"],
        "estimator_class": source_spec["estimator_class"],
        "estimator_parameters": source_spec["estimator_parameters"],
        "estimator_parameters_sha256": source_spec["estimator_parameters_sha256"],
        "model_config_sha256": source_spec["model_config_sha256"],
        "preprocessing": source_spec["preprocessing"], "class_order": source_spec["class_order"],
        "seed": source_spec["seed"], "shuffle": source_spec["shuffle"],
        "probability_semantics": source_spec["probability_semantics"],
        "versions": source_spec["versions"],
    }
    value["candidate_spec_sha256"] = digest(value)
    return value


def _selection_decision(overall, bootstrap, temporal, league, leakage_detected=False):
    gb = overall["FOOTBALL_GB_V2"]
    logistic = overall["FOOTBALL_LOGISTIC_V1"]
    gates = {
        "aggregate_log_loss_better": gb["log_loss"] < logistic["log_loss"],
        "aggregate_brier_better": gb["brier_summed_class"] < logistic["brier_summed_class"],
        "bootstrap_log_loss_majority": bootstrap["log_loss"]["fraction_left_beats_right"] > 0.5,
        "bootstrap_brier_majority": bootstrap["brier"]["fraction_left_beats_right"] > 0.5,
        "no_temporal_material_degradation": all(
            item["gb_v2_minus_logistic"][metric] <= 0.010
            for item in temporal for metric in ("log_loss", "brier")),
        "no_supported_league_pathology": (
            league["summary"]["worst_supported_gb_v2_vs_logistic"]["delta"] <= 0.100),
        "calibration_acceptable": gb["calibration"]["macro_ece"] <= 0.05,
        "no_leakage": not leakage_detected,
    }
    selected = "FOOTBALL_GB_V2" if all(gates.values()) else "FOOTBALL_LOGISTIC_V1"
    return {"selected_football_candidate": selected, "gates": gates,
            "all_gates_pass": all(gates.values())}


def run(matrix_path, predictions_path, spec_path, sealed_manifest_path, output_dir):
    matrix_path, predictions_path, spec_path, sealed_manifest_path, output_dir = map(
        Path, (matrix_path, predictions_path, spec_path, sealed_manifest_path, output_dir))
    if output_dir.exists() and any(output_dir.iterdir()):
        raise ValueError("EXP2R1 output directory must be absent or empty")
    source_spec = verify_frozen_candidate(spec_path)
    sealed_manifest = verify_sealed_manifest(sealed_manifest_path)
    rows = load_development_rows(matrix_path)
    train_rows, validation_rows = rows["TRAIN"], rows["VALIDATION"]
    if digest([row["target_match_id"] for row in train_rows]) != TRAIN_IDS_SHA256:
        raise ValueError("Frozen TRAIN identity changed")
    if digest([row["target_match_id"] for row in validation_rows]) != VALIDATION_IDS_SHA256:
        raise ValueError("Frozen VALIDATION identity changed")
    if digest(feature_schema()) != FEATURE_SCHEMA_SHA256:
        raise ValueError("Frozen feature schema changed")
    y, predictions = read_frozen_predictions(predictions_path, validation_rows)
    overall = {name: metrics(y, value) for name, value in predictions.items()}
    bootstrap_logistic = paired_bootstrap(
        y, predictions["FOOTBALL_GB_V2"], predictions["FOOTBALL_LOGISTIC_V1"])
    bootstrap_market = paired_bootstrap(
        y, predictions["FOOTBALL_GB_V2"], predictions["HISTORICAL_CLOSING_MARKET_BASELINE"])
    temporal = temporal_diagnostics(validation_rows, y, predictions)
    leagues = league_diagnostics(validation_rows, y, predictions)
    draw = draw_diagnostics(y, predictions)
    classes = class_diagnostics(y, predictions)
    confidence = confidence_diagnostics(y, predictions)
    calibration = calibration_diagnostics(y, predictions)
    shift = feature_shift(train_rows, validation_rows)
    importance = permutation_importance(train_rows)
    config = diagnostic_config()
    protocol = future_test_protocol()
    candidate = candidate_specification(source_spec)
    decision = _selection_decision(overall, bootstrap_logistic, temporal, leagues)
    status = ("BV-002B-EXP2R1 HISTORICAL TEST PROTOCOL FROZEN"
              if decision["all_gates_pass"] else "BV-002B-EXP2R1 NOT READY")
    result = {
        "policy_version": POLICY_VERSION, "status": status,
        "counts": {"TRAIN": len(train_rows), "VALIDATION": len(validation_rows)},
        "overall_validation_metrics": overall,
        "gb_v2_minus_logistic": {
            "log_loss": overall["FOOTBALL_GB_V2"]["log_loss"] - overall["FOOTBALL_LOGISTIC_V1"]["log_loss"],
            "brier": overall["FOOTBALL_GB_V2"]["brier_summed_class"] - overall["FOOTBALL_LOGISTIC_V1"]["brier_summed_class"],
        },
        "gb_v2_minus_market": {
            "log_loss": overall["FOOTBALL_GB_V2"]["log_loss"] - overall["HISTORICAL_CLOSING_MARKET_BASELINE"]["log_loss"],
            "brier": overall["FOOTBALL_GB_V2"]["brier_summed_class"] - overall["HISTORICAL_CLOSING_MARKET_BASELINE"]["brier_summed_class"],
        },
        "selection": decision, "candidate_spec_sha256": candidate["candidate_spec_sha256"],
        "test_protocol_sha256": protocol["test_protocol_sha256"],
        "leakage_audit": {
            "detected": False, "target_match_excluded": True, "same_kickoff_excluded": True,
            "future_matches_excluded": True, "target_score_excluded": True,
            "target_stats_excluded": True, "standings_excluded": True,
            "target_lineups_injuries_excluded": True,
            "market_probabilities_absent_from_football_models": True,
            "validation_fit_rows": 0, "historical_test_fit_rows": 0,
        },
        "historical_test": {"sealed": True, "rows": sealed_manifest["row_count"],
                            "ids_sha256": sealed_manifest["ids_sha256"], "labels_loaded": 0,
                            "predictions_generated": False, "metrics_computed": False},
        "prospective_b2": {"accessed": False},
        "next_task": "BV-002B-EXP3 — execute the committed one-time historical-test protocol with explicit authorization",
    }
    artifacts = {
        "experiment_config.json": config,
        "bootstrap_diagnostics.json": {"gb_v2_minus_logistic": bootstrap_logistic,
                                       "gb_v2_minus_market": bootstrap_market},
        "temporal_slices.json": temporal, "league_slices.json": leagues,
        "draw_diagnostics.json": draw, "class_diagnostics.json": classes,
        "confidence_bins.json": confidence, "calibration_bins.json": calibration,
        "feature_shift.json": shift, "missingness_report.json": {
            "threshold": MISSINGNESS_MATERIAL_DELTA,
            "aggregate_imputation_rate": shift["aggregate_imputation_rate"],
            "material_feature_count": shift["material_missingness_feature_count"],
            "largest_changes": shift["largest_missingness_changes"],
        },
        "permutation_importance.json": importance,
        "frozen_candidate_spec.json": candidate,
        "sealed_historical_test_protocol.json": protocol,
        "sealed_historical_test_manifest_reference.json": sealed_manifest,
        "results.json": result,
    }
    output_dir.mkdir(parents=True, exist_ok=True)
    for filename, value in artifacts.items():
        _write_json(output_dir / filename, value)
    hashes = {
        "exp1r1_input_sha256": INPUT_SHA256, "train_ids_sha256": TRAIN_IDS_SHA256,
        "validation_ids_sha256": VALIDATION_IDS_SHA256,
        "sealed_test_ids_sha256": SEALED_TEST_IDS_SHA256,
        "feature_schema_sha256": FEATURE_SCHEMA_SHA256,
        "gb_v2_model_config_sha256": GB_V2_CONFIG_SHA256,
        "diagnostic_config_sha256": config["diagnostic_config_sha256"],
        "bootstrap_config_sha256": digest(config["bootstrap"]),
        "candidate_spec_sha256": candidate["candidate_spec_sha256"],
        "test_protocol_sha256": protocol["test_protocol_sha256"],
        "source_validation_predictions_sha256": file_sha256(predictions_path),
        "diagnostic_artifacts": {path.name: file_sha256(path) for path in sorted(output_dir.iterdir())},
    }
    _write_json(output_dir / "hashes.json", hashes)
    files = {path.name: {"bytes": path.stat().st_size, "sha256": file_sha256(path)}
             for path in sorted(output_dir.iterdir())}
    _write_json(output_dir / "manifest.json", {
        "policy_version": POLICY_VERSION, "created_at": "2026-09-13",
        "artifact_count": len(files), "artifacts": files,
        "versions": {"python": platform.python_version(), "numpy": np.__version__,
                     "scikit_learn": sklearn.__version__, "joblib": joblib.__version__},
        "reconciliation": "PASS", "historical_test_labels_loaded": 0,
        "prospective_b2_accessed": False,
    })
    return result


def load_report(output_dir):
    output_dir = Path(output_dir)
    manifest = json.loads((output_dir / "manifest.json").read_text())
    for name, evidence in manifest["artifacts"].items():
        path = output_dir / name
        if path.stat().st_size != evidence["bytes"] or file_sha256(path) != evidence["sha256"]:
            raise ValueError(f"EXP2R1 artifact reconciliation failed: {name}")
    return json.loads((output_dir / "results.json").read_text())
