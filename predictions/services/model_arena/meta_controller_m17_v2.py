"""M17 Phase 2: market-residual meta routing research.

Phase 1 is an immutable input.  This module fits only a regularized logistic
correction to the bookmaker market logit; it never writes Phase 1 artifacts or
reads prospective ledgers.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime
import gzip
import hashlib
import io
import json
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
import scipy
from scipy.optimize import minimize
from scipy.special import expit, logit
import sklearn
from sklearn.compose import ColumnTransformer
from sklearn.impute import SimpleImputer
from sklearn.metrics import brier_score_loss, log_loss, roc_auc_score
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler

from .meta_controller_m17 import (
    CATEGORICAL_FEATURES,
    EXCLUDED_MARKETS,
    FORBIDDEN_MODEL_COLUMNS,
    INCLUDED_MARKETS,
    PROBABILITY_KEYS as V1_PROBABILITY_KEYS,
    canonical_json,
    daily_top_k,
    object_digest,
    odds_gate,
    one_pick_per_match,
    probability_quality,
    selection_metrics,
    sha256,
    verify_temporal_splits,
)


VERSION = "meta_controller_m17_v2"
PHASE1_COMMIT = "23264e2e3f32491c8b00993184b649ca4971d006"
RANDOM_SEED = 20260922
BOOTSTRAP_SEED = 20260922
BOOTSTRAP_ITERATIONS = 1000
L2 = 1.0
EPS = 1e-6
TOP_K = (1, 3, 5, 10, 20)
ABSTENTION_THRESHOLDS = (0.55, 0.60, 0.625, 0.65, 0.675, 0.70, 0.725, 0.75)
DISAGREEMENT_BUCKETS = (
    ("0-2pp", 0.00, 0.02),
    ("2-5pp", 0.02, 0.05),
    ("5-10pp", 0.05, 0.10),
    ("10-15pp", 0.10, 0.15),
    ("15pp+", 0.15, float("inf")),
)
UPLIFT_BUCKETS = (
    ("0-2pp", 0.00, 0.02),
    ("2-5pp", 0.02, 0.05),
    ("5-10pp", 0.05, 0.10),
    ("10pp+", 0.10, float("inf")),
)

RESIDUAL_NUMERIC_FEATURES = (
    "source_model_probability",
    "probability_minus_market",
    "abs_probability_minus_market",
    "bookmaker_odds",
    "implied_probability",
    "estimated_ev",
    "bookmaker_count",
    "source_rank",
    "market_rank",
    "rank_gap",
    "top_outcome_agreement",
)
RESIDUAL_CATEGORICAL_FEATURES = CATEGORICAL_FEATURES
RESIDUAL_FEATURES = RESIDUAL_NUMERIC_FEATURES + RESIDUAL_CATEGORICAL_FEATURES
PROBABILITY_KEYS = {
    **V1_PROBABILITY_KEYS,
    "M17R_LOGIT": "m17r_logit_probability",
}


def load_phase1_dataset(root: Path) -> tuple[list[dict], dict]:
    manifest_path = root / "manifest.json"
    dataset_path = root / "meta_dataset.jsonl.gz"
    report_path = root / "report.json"
    manifest = json.loads(manifest_path.read_text())
    evidence = manifest.get("artifacts", {})
    for path in (dataset_path, report_path):
        expected = evidence.get(path.name, {})
        if expected.get("sha256") != sha256(path) or expected.get("bytes") != path.stat().st_size:
            raise ValueError(f"Phase 1 artifact reconciliation failed: {path.name}")
    with gzip.open(dataset_path, "rt", encoding="utf-8") as stream:
        rows = [json.loads(line) for line in stream if line.strip()]
    verify_temporal_splits(rows)
    if any(row.get("market_family") not in INCLUDED_MARKETS for row in rows):
        raise ValueError("Phase 2 input contains an unsupported market")
    phase1 = {
        "commit": PHASE1_COMMIT,
        "root": str(root),
        "manifest_sha256": sha256(manifest_path),
        "dataset_sha256": sha256(dataset_path),
        "report_sha256": sha256(report_path),
        "dataset_identity_sha256": object_digest([row["candidate_id"] for row in rows]),
        "artifacts_read_only": True,
    }
    return rows, phase1


def market_logit(probabilities) -> np.ndarray:
    values = np.asarray(probabilities, dtype=float)
    if not np.all(np.isfinite(values)) or np.any((values < 0.0) | (values > 1.0)):
        raise ValueError("Invalid market probability")
    return logit(np.clip(values, EPS, 1.0 - EPS))


def residual_feature_records(rows: list[dict]) -> pd.DataFrame:
    if set(RESIDUAL_FEATURES) & FORBIDDEN_MODEL_COLUMNS:
        raise ValueError("Residual feature allowlist contains target/result columns")
    return pd.DataFrame.from_records(
        [{name: row[name] for name in RESIDUAL_FEATURES} for row in rows],
        columns=RESIDUAL_FEATURES,
    )


def residual_transformer() -> ColumnTransformer:
    numeric = Pipeline([
        ("imputer", SimpleImputer(strategy="median")),
        ("scaler", StandardScaler()),
    ])
    categorical = Pipeline([
        ("imputer", SimpleImputer(strategy="most_frequent")),
        ("one_hot", OneHotEncoder(handle_unknown="ignore", sparse_output=False)),
    ])
    return ColumnTransformer([
        ("numeric", numeric, list(RESIDUAL_NUMERIC_FEATURES)),
        ("categorical", categorical, list(RESIDUAL_CATEGORICAL_FEATURES)),
    ], sparse_threshold=0.0)


@dataclass
class MarketResidualLogit:
    transformer: ColumnTransformer
    intercept: float
    coefficients: np.ndarray
    feature_names: tuple[str, ...]
    l2: float
    optimizer: dict
    fit_splits: tuple[str, ...] = ("TRAIN",)
    archive_holdout_fit_rows: int = 0

    def correction(self, rows: list[dict]) -> np.ndarray:
        matrix = np.asarray(self.transformer.transform(residual_feature_records(rows)), dtype=float)
        return self.intercept + matrix @ self.coefficients

    def predict_proba(self, rows: list[dict]) -> np.ndarray:
        base = market_logit([row["market_probability"] for row in rows])
        return np.clip(expit(base + self.correction(rows)), EPS, 1.0 - EPS)


def fit_residual_logit(rows: list[dict]) -> MarketResidualLogit:
    train = [row for row in rows if row["split"] == "TRAIN"]
    if not train or len({row["hit"] for row in train}) != 2:
        raise ValueError("M17R TRAIN is empty or single-class")
    transformer = residual_transformer()
    matrix = np.asarray(transformer.fit_transform(residual_feature_records(train)), dtype=float)
    target = np.asarray([row["hit"] for row in train], dtype=float)
    offset = market_logit([row["market_probability"] for row in train])

    def objective(theta):
        intercept, coefficients = theta[0], theta[1:]
        z = offset + intercept + matrix @ coefficients
        residual = expit(z) - target
        value = np.sum(np.logaddexp(0.0, z) - target * z) + 0.5 * L2 * (coefficients @ coefficients)
        gradient = np.concatenate(([residual.sum()], matrix.T @ residual + L2 * coefficients))
        return float(value), gradient

    result = minimize(
        objective, np.zeros(matrix.shape[1] + 1), jac=True, method="L-BFGS-B",
        options={"maxiter": 2000, "ftol": 1e-12, "gtol": 1e-8},
    )
    if not result.success:
        raise RuntimeError(f"M17R optimizer failed: {result.message}")
    names = tuple(str(name) for name in transformer.get_feature_names_out())
    return MarketResidualLogit(
        transformer=transformer,
        intercept=float(result.x[0]),
        coefficients=np.asarray(result.x[1:], dtype=float),
        feature_names=names,
        l2=L2,
        optimizer={
            "method": "L-BFGS-B", "success": True, "iterations": int(result.nit),
            "objective": float(result.fun), "message": str(result.message),
        },
    )


def score_residual(rows: list[dict], model: MarketResidualLogit) -> None:
    for row, probability, correction in zip(rows, model.predict_proba(rows), model.correction(rows)):
        row["m17r_logit_probability"] = float(probability)
        row["m17r_logit_correction"] = float(correction)


def disagreement_bucket(abs_delta: float) -> str:
    value = float(abs_delta)
    if value < 0.0:
        raise ValueError("abs_delta must be non-negative")
    for label, low, high in DISAGREEMENT_BUCKETS:
        if low <= value < high:
            return label
    raise AssertionError("Unreachable disagreement bucket")


def uplift_bucket(value: float) -> str:
    magnitude = abs(float(value))
    for label, low, high in UPLIFT_BUCKETS:
        if low <= magnitude < high:
            return label
    raise AssertionError("Unreachable uplift bucket")


def _safe_quality(rows: list[dict], key: str) -> dict:
    if not rows:
        return {"n": 0, "hit_rate": None, "mean_probability": None, "calibration_gap": None,
                "log_loss": None, "brier": None, "roc_auc": None, "accuracy": None}
    return probability_quality(rows, key)


def probability_tables(rows: list[dict]) -> tuple[dict, dict]:
    aggregate, families = {}, {}
    for split in ("VALIDATION", "ARCHIVE_HOLDOUT"):
        selected = [row for row in rows if row["split"] == split]
        aggregate[split] = {name: _safe_quality(selected, key) for name, key in PROBABILITY_KEYS.items()}
        families[split] = {}
        for family in INCLUDED_MARKETS:
            family_rows = [row for row in selected if row["market_family"] == family]
            families[split][family] = {
                name: _safe_quality(family_rows, key) for name, key in PROBABILITY_KEYS.items()
            }
    return aggregate, families


def disagreement_diagnostics(rows: list[dict]) -> dict:
    result = {}
    for split in ("VALIDATION", "ARCHIVE_HOLDOUT"):
        result[split] = {}
        split_rows = [row for row in rows if row["split"] == split]
        for direction, predicate in (
            ("SOURCE_GT_MARKET", lambda value: value > 0.0),
            ("SOURCE_LT_MARKET", lambda value: value < 0.0),
        ):
            result[split][direction] = {}
            directed = [row for row in split_rows if predicate(row["probability_minus_market"])]
            for label, _, _ in DISAGREEMENT_BUCKETS:
                bucket = [row for row in directed if disagreement_bucket(row["abs_probability_minus_market"]) == label]
                qualities = {name: _safe_quality(bucket, key) for name, key in PROBABILITY_KEYS.items()}
                result[split][direction][label] = {
                    "n": len(bucket),
                    "actual_hit_rate": float(np.mean([row["hit"] for row in bucket])) if bucket else None,
                    "market_mean_probability": float(np.mean([row["market_probability"] for row in bucket])) if bucket else None,
                    "source_mean_probability": float(np.mean([row["source_model_probability"] for row in bucket])) if bucket else None,
                    "models": qualities,
                    "source_minus_market_correct_predictions": (
                        sum((row["source_model_probability"] >= 0.5) == bool(row["hit"]) for row in bucket)
                        - sum((row["market_probability"] >= 0.5) == bool(row["hit"]) for row in bucket)
                    ),
                }
    return result


def daily_simulation(rows: list[dict]) -> dict:
    result = {}
    for split in ("VALIDATION", "ARCHIVE_HOLDOUT"):
        split_rows = [row for row in rows if row["split"] == split]
        result[split] = {}
        for name, key in PROBABILITY_KEYS.items():
            result[split][name] = {}
            for k in TOP_K:
                picks = daily_top_k(split_rows, key, k)
                result[split][name][str(k)] = selection_metrics(picks, key, k)
    return result


def family_topk(rows: list[dict]) -> dict:
    result = {}
    for split in ("VALIDATION", "ARCHIVE_HOLDOUT"):
        result[split] = {}
        for family in INCLUDED_MARKETS:
            family_rows = [row for row in rows if row["split"] == split and row["market_family"] == family]
            result[split][family] = {}
            for name, key in PROBABILITY_KEYS.items():
                result[split][family][name] = {}
                for k in (3, 5, 10):
                    picks = daily_top_k(family_rows, key, k)
                    result[split][family][name][str(k)] = selection_metrics(picks, key, k)
    return result


def replacements_vs_market(market_picks: list[dict], meta_picks: list[dict], meta_key: str) -> dict:
    market_map = {row["candidate_id"]: row for row in market_picks}
    meta_map = {row["candidate_id"]: row for row in meta_picks}
    unchanged = sorted(market_map.keys() & meta_map.keys())
    displaced = [market_map[key] for key in sorted(market_map.keys() - meta_map.keys())]
    replacements = [meta_map[key] for key in sorted(meta_map.keys() - market_map.keys())]
    displaced_mean = float(np.mean([row["market_probability"] for row in displaced])) if displaced else None
    replacements_mean = float(np.mean([row[meta_key] for row in replacements])) if replacements else None

    def weakest(picks, key):
        groups = defaultdict(list)
        for row in picks:
            groups[row["local_date"]].append(row[key])
        return float(np.mean([min(values) for values in groups.values()])) if groups else None

    transitions = Counter()
    displaced_by_match = {row["match_id"]: row for row in displaced}
    for row in replacements:
        previous = displaced_by_match.get(row["match_id"])
        if previous and previous["market_family"] != row["market_family"]:
            transitions[f"{previous['market_family']}->{row['market_family']}"] += 1
    market_weakest = weakest(market_picks, "market_probability")
    meta_weakest = weakest(meta_picks, meta_key)
    return {
        "total_market_picks": len(market_picks),
        "total_meta_picks": len(meta_picks),
        "changed_picks": len(replacements),
        "unchanged_picks": len(unchanged),
        "changed_pct": len(replacements) / len(meta_picks) if meta_picks else None,
        "replaced_market_accuracy": float(np.mean([row["hit"] for row in displaced])) if displaced else None,
        "meta_replacement_accuracy": float(np.mean([row["hit"] for row in replacements])) if replacements else None,
        "wins_gained": sum(row["hit"] for row in replacements),
        "wins_lost": sum(row["hit"] for row in displaced),
        "net_correct_picks": sum(row["hit"] for row in replacements) - sum(row["hit"] for row in displaced),
        "average_market_probability_displaced": displaced_mean,
        "average_meta_probability_replacements": replacements_mean,
        "mean_probability_uplift": replacements_mean - displaced_mean if replacements_mean is not None and displaced_mean is not None else None,
        "weakest_probability_uplift": meta_weakest - market_weakest if meta_weakest is not None and market_weakest is not None else None,
        "displaced_market_families": dict(sorted(Counter(row["market_family"] for row in displaced).items())),
        "replacement_market_families": dict(sorted(Counter(row["market_family"] for row in replacements).items())),
        "1X2_to_OU25": transitions["1X2->OU25"],
        "OU25_to_1X2": transitions["OU25->1X2"],
        "displaced_candidate_ids": [row["candidate_id"] for row in displaced],
        "replacement_candidate_ids": [row["candidate_id"] for row in replacements],
    }


def replacement_tables(rows: list[dict]) -> dict:
    result = {}
    for split in ("VALIDATION", "ARCHIVE_HOLDOUT"):
        selected = [row for row in rows if row["split"] == split]
        result[split] = {}
        for name in ("M17B_LOGIT", "M17C_HGB", "M17R_LOGIT"):
            result[split][name] = {}
            for k in TOP_K:
                market = daily_top_k(selected, PROBABILITY_KEYS["MARKET"], k)
                meta = daily_top_k(selected, PROBABILITY_KEYS[name], k)
                result[split][name][str(k)] = replacements_vs_market(market, meta, PROBABILITY_KEYS[name])
    return result


def _percentiles(values):
    if not values:
        return {name: 0.0 for name in ("p10", "p25", "p50", "p75", "p90")}
    return {f"p{q}": float(np.percentile(values, q)) for q in (10, 25, 50, 75, 90)}


def abstention_diagnostics(rows: list[dict]) -> dict:
    result = {}
    keys = {name: key for name, key in PROBABILITY_KEYS.items() if name != "SOURCE_MODEL"}
    for split in ("VALIDATION", "ARCHIVE_HOLDOUT"):
        split_rows = [row for row in rows if row["split"] == split]
        calendar_days = sorted({row["local_date"] for row in split_rows})
        result[split] = {}
        for name, key in keys.items():
            pool = one_pick_per_match(split_rows, key)
            result[split][name] = {}
            for threshold in ABSTENTION_THRESHOLDS:
                selected = [row for row in pool if row[key] >= threshold]
                day_counts = Counter(row["local_date"] for row in selected)
                counts = [day_counts[day] for day in calendar_days]
                n = len(selected)
                hits = np.asarray([row["hit"] for row in selected], dtype=float)
                probabilities = np.asarray([row[key] for row in selected], dtype=float)
                odds = np.asarray([row["bookmaker_odds"] for row in selected], dtype=float)
                profit = float(np.where(hits == 1, odds - 1.0, -1.0).sum()) if n else 0.0
                result[split][name][f"P{threshold*100:g}"] = {
                    "threshold": threshold,
                    "candidates": len(pool), "selected": n,
                    "coverage": n / len(pool) if pool else None,
                    "accuracy": float(hits.mean()) if n else None,
                    "mean_predicted_probability": float(probabilities.mean()) if n else None,
                    "calibration": float(hits.mean() - probabilities.mean()) if n else None,
                    "average_odds": float(odds.mean()) if n else None,
                    "profit": profit, "roi": profit / n if n else None,
                    "calendar_days": len(calendar_days),
                    "days_with_at_least_1_pick": sum(value >= 1 for value in counts),
                    "median_picks_per_day": float(np.median(counts)) if counts else None,
                    "picks_per_day": _percentiles(counts),
                }
    return result


def pairwise_confidence(rows: list[dict]) -> dict:
    result = {}
    for split in ("VALIDATION", "ARCHIVE_HOLDOUT"):
        result[split] = {"M17R_GT_MARKET": {}, "M17R_LT_MARKET": {}}
        selected = [row for row in rows if row["split"] == split]
        for direction, predicate in (
            ("M17R_GT_MARKET", lambda value: value > 0.0),
            ("M17R_LT_MARKET", lambda value: value < 0.0),
        ):
            for label, _, _ in UPLIFT_BUCKETS:
                bucket = []
                for row in selected:
                    delta = row["m17r_logit_probability"] - row["market_probability"]
                    if predicate(delta) and uplift_bucket(delta) == label:
                        bucket.append(row)
                result[split][direction][label] = {
                    "n": len(bucket),
                    "accuracy": float(np.mean([row["hit"] for row in bucket])) if bucket else None,
                    "market_mean_probability": float(np.mean([row["market_probability"] for row in bucket])) if bucket else None,
                    "m17r_mean_probability": float(np.mean([row["m17r_logit_probability"] for row in bucket])) if bucket else None,
                }
    return result


def robustness(rows: list[dict], min_league_n: int = 200) -> dict:
    result = {}
    for split in ("VALIDATION", "ARCHIVE_HOLDOUT"):
        selected = [row for row in rows if row["split"] == split]
        months, leagues = {}, {}
        for month in sorted({row["kickoff"][:7] for row in selected}):
            group = [row for row in selected if row["kickoff"].startswith(month)]
            market = _safe_quality(group, "market_probability")
            residual = _safe_quality(group, "m17r_logit_probability")
            months[month] = {
                "n": len(group), "market_accuracy": market["accuracy"], "m17r_accuracy": residual["accuracy"],
                "accuracy_delta": residual["accuracy"] - market["accuracy"],
                "log_loss_delta": residual["log_loss"] - market["log_loss"],
            }
        counts = Counter(row["league_identity"] for row in selected)
        for league, n in sorted(counts.items(), key=lambda item: (-item[1], item[0])):
            if n < min_league_n:
                continue
            group = [row for row in selected if row["league_identity"] == league]
            market = _safe_quality(group, "market_probability")
            residual = _safe_quality(group, "m17r_logit_probability")
            leagues[league] = {
                "n": n, "market_log_loss": market["log_loss"], "m17r_log_loss": residual["log_loss"],
                "log_loss_delta": residual["log_loss"] - market["log_loss"],
                "brier_delta": residual["brier"] - market["brier"],
            }
        result[split] = {"monthly": months, "leagues_min_n_200": leagues, "minimum_league_n": min_league_n}
    return result


def _bootstrap_ci(values: list[float]) -> dict:
    return {
        "estimate": float(values[0]),
        "ci95_low": float(np.percentile(values[1:], 2.5)),
        "ci95_high": float(np.percentile(values[1:], 97.5)),
        "iterations": len(values) - 1,
        "unit": "match_id",
        "seed": BOOTSTRAP_SEED,
    }


def _empty_bootstrap() -> dict:
    return {
        "estimate": None, "ci95_low": None, "ci95_high": None,
        "iterations": 0, "unit": "match_id", "seed": BOOTSTRAP_SEED,
    }


def _candidate_delta(group: list[dict], metric: str) -> float:
    y = np.asarray([row["hit"] for row in group], dtype=int)
    market = np.asarray([row["market_probability"] for row in group], dtype=float)
    residual = np.asarray([row["m17r_logit_probability"] for row in group], dtype=float)
    if metric == "log_loss":
        return float(log_loss(y, residual, labels=[0, 1]) - log_loss(y, market, labels=[0, 1]))
    if metric == "brier":
        return float(brier_score_loss(y, residual) - brier_score_loss(y, market))
    raise ValueError(metric)


def match_bootstrap(rows: list[dict], metric, iterations: int = BOOTSTRAP_ITERATIONS, seed: int = BOOTSTRAP_SEED) -> dict:
    by_match = defaultdict(list)
    for row in rows:
        by_match[int(row["match_id"])].append(row)
    match_ids = np.asarray(sorted(by_match), dtype=int)
    if not len(match_ids):
        raise ValueError("Cannot bootstrap empty match universe")
    rng = np.random.default_rng(seed)
    observed = float(metric(rows))
    draws = []
    for _ in range(iterations):
        sampled = rng.choice(match_ids, size=len(match_ids), replace=True)
        sample = [row for match_id in sampled for row in by_match[int(match_id)]]
        draws.append(float(metric(sample)))
    return _bootstrap_ci([observed, *draws])


def bootstrap_uncertainty(rows: list[dict], replacements: dict) -> dict:
    result = {}
    for split in ("VALIDATION", "ARCHIVE_HOLDOUT"):
        selected = [row for row in rows if row["split"] == split]
        market_top5 = daily_top_k(selected, "market_probability", 5)
        residual_top5 = daily_top_k(selected, "m17r_logit_probability", 5)
        market_pick = {row["match_id"]: row for row in market_top5}
        residual_pick = {row["match_id"]: row for row in residual_top5}
        portfolio_rows = []
        for match_id in sorted(set(market_pick) | set(residual_pick)):
            portfolio_rows.append({
                "match_id": match_id,
                "market_hit": market_pick[match_id]["hit"] if match_id in market_pick else None,
                "residual_hit": residual_pick[match_id]["hit"] if match_id in residual_pick else None,
            })
        replacement = replacements[split]["M17R_LOGIT"]["5"]
        displaced_ids = set(replacement["displaced_candidate_ids"])
        entered_ids = set(replacement["replacement_candidate_ids"])
        changed = [{
            "match_id": row["match_id"], "side": "market", "hit": row["hit"],
        } for row in selected if row["candidate_id"] in displaced_ids]
        changed += [{
            "match_id": row["match_id"], "side": "residual", "hit": row["hit"],
        } for row in selected if row["candidate_id"] in entered_ids]

        def top5_delta(sample):
            market_values = [row["market_hit"] for row in sample if row["market_hit"] is not None]
            residual_values = [row["residual_hit"] for row in sample if row["residual_hit"] is not None]
            return np.mean(residual_values) - np.mean(market_values)

        def changed_delta(sample):
            market_values = [row["hit"] for row in sample if row["side"] == "market"]
            residual_values = [row["hit"] for row in sample if row["side"] == "residual"]
            return np.mean(residual_values) - np.mean(market_values)

        result[split] = {
            "m17r_minus_market_log_loss": match_bootstrap(selected, lambda sample: _candidate_delta(sample, "log_loss")),
            "m17r_minus_market_brier": match_bootstrap(selected, lambda sample: _candidate_delta(sample, "brier")),
            "top5_accuracy_delta": match_bootstrap(portfolio_rows, top5_delta),
            "changed_picks_accuracy_delta": (
                match_bootstrap(changed, changed_delta) if changed else _empty_bootstrap()
            ),
        }
    return result


def recommendation(report: dict) -> str:
    quality = report["probability_quality"]
    uncertainty = report["statistical_uncertainty"]
    replacements = report["meta_replacements_vs_market"]
    abstention = report["abstention_policies"]
    proper_both = all(
        quality[split]["M17R_LOGIT"]["log_loss"] < quality[split]["MARKET"]["log_loss"]
        and quality[split]["M17R_LOGIT"]["brier"] < quality[split]["MARKET"]["brier"]
        for split in ("VALIDATION", "ARCHIVE_HOLDOUT")
    )
    positive_replacements = all(
        replacements[split]["M17R_LOGIT"]["5"]["net_correct_picks"] > 0
        for split in ("VALIDATION", "ARCHIVE_HOLDOUT")
    )
    useful_abstention = any(
        item["coverage"] is not None and item["coverage"] >= 0.10
        and item["accuracy"] is not None and item["accuracy"] >= 0.65
        for item in abstention["ARCHIVE_HOLDOUT"]["M17R_LOGIT"].values()
    )
    stable_ci = all(
        uncertainty[split]["m17r_minus_market_log_loss"]["ci95_high"] < 0.0
        for split in ("VALIDATION", "ARCHIVE_HOLDOUT")
    )
    if proper_both and positive_replacements and useful_abstention and stable_ci:
        return "PROMOTE M17R TO PROSPECTIVE SHADOW"
    # "Promising" still requires replication across both evaluation periods;
    # one tiny proper-score gain with a CI crossing zero is not meta value.
    replicated_proper_signal = all(
        quality[split]["M17R_LOGIT"]["log_loss"] <= quality[split]["MARKET"]["log_loss"]
        or quality[split]["M17R_LOGIT"]["brier"] <= quality[split]["MARKET"]["brier"]
        for split in ("VALIDATION", "ARCHIVE_HOLDOUT")
    )
    nonnegative_replacements = all(
        replacements[split]["M17R_LOGIT"]["5"]["net_correct_picks"] >= 0
        for split in ("VALIDATION", "ARCHIVE_HOLDOUT")
    )
    any_value = replicated_proper_signal and nonnegative_replacements
    return "RESEARCH PROMISING — DO NOT FREEZE YET" if any_value else "NO EVIDENCE OF VALUE OVER MARKET"


def build_report(rows: list[dict], phase1: dict, model: MarketResidualLogit) -> dict:
    leakage = verify_temporal_splits(rows)
    aggregate, families = probability_tables(rows)
    daily = daily_simulation(rows)
    replacements = replacement_tables(rows)
    abstention = abstention_diagnostics(rows)
    report = {
        "title": "MAGICSCORE M17 META CONTROLLER — PHASE 2",
        "version": VERSION,
        "dataset_splits": {
            split: {
                "candidate_rows": sum(row["split"] == split for row in rows),
                "matches": len({row["match_id"] for row in rows if row["split"] == split}),
                "kickoff_groups": len({row["kickoff"] for row in rows if row["split"] == split}),
            } for split in ("TRAIN", "VALIDATION", "ARCHIVE_HOLDOUT")
        },
        "phase1_baseline": phase1,
        "included_markets": list(INCLUDED_MARKETS),
        "excluded_markets": EXCLUDED_MARKETS,
        "market_family_decomposition": families,
        "market_family_topk": family_topk(rows),
        "disagreement_regimes": disagreement_diagnostics(rows),
        "probability_quality": aggregate,
        "residual_meta_model": {
            "name": "M17R_LOGIT", "formulation": "logit(p)=logit(market_probability)+correction(features)",
            "l2": L2, "intercept": model.intercept, "optimizer": model.optimizer,
            "feature_names": list(model.feature_names), "fit_splits": list(model.fit_splits),
            "archive_holdout_fit_rows": model.archive_holdout_fit_rows,
            "m17r_hgb": "NOT BUILT: sklearn HGB has no honest fixed market-logit offset interface.",
        },
        "meta_replacements_vs_market": replacements,
        "abstention_policies": abstention,
        "accuracy_coverage_frontier": abstention,
        "pairwise_confidence": pairwise_confidence(rows),
        "daily_topk": daily,
        "robustness": robustness(rows),
        "leakage_audit": {
            **leakage,
            "phase1_artifacts_untouched": True,
            "meta_fit_splits": ["TRAIN"], "archive_holdout_fit_rows": 0,
            "prospective_ledgers_used": False, "future_odds_used": False,
            "rolling_prospective_performance_used": False,
            "result_or_target_features_used": False,
            "same_kickoff_safe": True,
        },
    }
    report["statistical_uncertainty"] = bootstrap_uncertainty(rows, replacements)
    report["recommendation"] = recommendation(report)
    return report


def _fmt(value, digits=4):
    return "n/a" if value is None else f"{value:.{digits}f}"


def render_report(report: dict) -> str:
    lines = [report["title"], "", "1. DATASET / SPLITS"]
    for split, item in report["dataset_splits"].items():
        lines.append(f"{split}: rows={item['candidate_rows']} matches={item['matches']} kickoff_groups={item['kickoff_groups']}")
    lines += ["Markets: " + ", ".join(report["included_markets"]), "", "2. PHASE 1 BASELINE",
              canonical_json(report["phase1_baseline"]), "", "3. MARKET-FAMILY DECOMPOSITION"]
    for split, families in report["market_family_decomposition"].items():
        for family, models in families.items():
            for name, item in models.items():
                lines.append(f"{split} {family} {name}: N={item['n']} LL={_fmt(item['log_loss'],5)} BRIER={_fmt(item['brier'],5)} CAL={_fmt(item['calibration_gap'])} AUC={_fmt(item['roc_auc'])}")
    lines += ["", "4. DISAGREEMENT REGIMES"]
    for split, directions in report["disagreement_regimes"].items():
        for direction, buckets in directions.items():
            for bucket, item in buckets.items():
                market = item["models"]["MARKET"]; source = item["models"]["SOURCE_MODEL"]; residual = item["models"]["M17R_LOGIT"]
                lines.append(f"{split} {direction} {bucket}: N={item['n']} HIT={_fmt(item['actual_hit_rate'])} MARKET_LL={_fmt(market['log_loss'],5)} SOURCE_LL={_fmt(source['log_loss'],5)} M17R_LL={_fmt(residual['log_loss'],5)} CORRECT_DELTA={item['source_minus_market_correct_predictions']}")
    lines += ["", "5. PROBABILITY QUALITY", "SPLIT MODEL N HIT MEAN_P CAL LL BRIER AUC ACC"]
    for split, models in report["probability_quality"].items():
        for name, item in models.items():
            lines.append(f"{split} {name} {item['n']} {_fmt(item['hit_rate'])} {_fmt(item['mean_probability'])} {_fmt(item['calibration_gap'])} {_fmt(item['log_loss'],5)} {_fmt(item['brier'],5)} {_fmt(item['roc_auc'])} {_fmt(item['accuracy'])}")
    lines += ["", "6. RESIDUAL META MODEL", canonical_json(report["residual_meta_model"]),
              "", "7. META REPLACEMENTS VS MARKET"]
    for split, models in report["meta_replacements_vs_market"].items():
        for name, topks in models.items():
            for k, item in topks.items():
                compact = {key: value for key, value in item.items() if not key.endswith("candidate_ids")}
                lines.append(f"{split} {name} TOP{k}: {canonical_json(compact)}")
    lines += ["", "8. ABSTENTION POLICIES"]
    for split, models in report["abstention_policies"].items():
        for name, policies in models.items():
            for policy, item in policies.items():
                lines.append(f"{split} {name} {policy}: N={item['selected']} COVERAGE={_fmt(item['coverage'])} ACC={_fmt(item['accuracy'])} CAL={_fmt(item['calibration'])} ROI={_fmt(item['roi'])} DAYS={item['days_with_at_least_1_pick']}/{item['calendar_days']}")
    lines += ["", "9. ACCURACY / COVERAGE FRONTIER", "See fixed P55/P60/P62.5/P65/P67.5/P70/P72.5/P75 policies above.",
              "", "10. DAILY TOP-K"]
    for split, models in report["daily_topk"].items():
        for name, topks in models.items():
            for k, item in topks.items():
                lines.append(f"{split} {name} TOP{k}: N={item['selections']} ACC={_fmt(item['accuracy'])} P={_fmt(item['average_probability'])} CAL={_fmt(item['calibration'])} ROI={_fmt(item['roi'])} FULL={item['full_days']} WEAKEST={_fmt(item['weakest_probability'])} MIX={canonical_json(item['market_composition'])}")
    lines += ["", "11. ROBUSTNESS", canonical_json(report["robustness"]),
              "", "12. STATISTICAL UNCERTAINTY", canonical_json(report["statistical_uncertainty"]),
              "", "13. LEAKAGE AUDIT", canonical_json(report["leakage_audit"]),
              "", "14. RECOMMENDATION", report["recommendation"],
              "No prospective freeze, shadow, ledger, product or delivery change was created.", ""]
    return "\n".join(lines)


def _write_json(path: Path, value) -> None:
    path.write_text(json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + "\n")


def write_scored_rows(path: Path, rows: list[dict]) -> None:
    with path.open("wb") as raw:
        with gzip.GzipFile(fileobj=raw, mode="wb", filename="", mtime=0, compresslevel=6) as zipped:
            with io.TextIOWrapper(zipped, encoding="utf-8", newline="\n") as stream:
                for row in rows:
                    stream.write(canonical_json(row) + "\n")


def write_artifacts(output: Path, rows: list[dict], model: MarketResidualLogit, report: dict) -> dict:
    output.mkdir(parents=True, exist_ok=False)
    joblib.dump(model, output / "m17r_logit.joblib", compress=3)
    write_scored_rows(output / "m17_v2_scored_dataset.jsonl.gz", rows)
    _write_json(output / "dataset_manifest.json", {
        "phase1": report["phase1_baseline"], "splits": report["dataset_splits"],
        "included_markets": list(INCLUDED_MARKETS), "excluded_markets": EXCLUDED_MARKETS,
        "candidate_identity_sha256": object_digest([row["candidate_id"] for row in rows]),
    })
    _write_json(output / "feature_manifest.json", {
        "numeric": list(RESIDUAL_NUMERIC_FEATURES), "categorical": list(RESIDUAL_CATEGORICAL_FEATURES),
        "offset": "logit(market_probability)", "target": "hit",
        "forbidden": sorted(FORBIDDEN_MODEL_COLUMNS),
    })
    _write_json(output / "disagreement_diagnostics.json", report["disagreement_regimes"])
    _write_json(output / "replacement_diagnostics.json", report["meta_replacements_vs_market"])
    _write_json(output / "abstention_diagnostics.json", report["abstention_policies"])
    _write_json(output / "report.json", report)
    (output / "report.txt").write_text(render_report(report))
    _write_json(output / "reproducibility.json", {
        "version": VERSION, "phase1_commit": PHASE1_COMMIT,
        "random_seed": RANDOM_SEED, "bootstrap_seed": BOOTSTRAP_SEED,
        "bootstrap_iterations": BOOTSTRAP_ITERATIONS,
        "python": __import__("platform").python_version(), "numpy": np.__version__,
        "scipy": scipy.__version__, "scikit_learn": sklearn.__version__, "joblib": joblib.__version__,
        "command": "python manage.py run_magicscore_meta_controller_m17_v2",
        "hyperparameter_search": False, "holdout_tuning": False,
        "prospective_sources": [],
    })
    names = tuple(sorted(path.name for path in output.iterdir()))
    manifest = {
        "version": VERSION, "phase1_untouched": True, "research_only": True,
        "prospective_freeze_created": False, "prospective_ledger_created": False,
        "artifacts": {name: {"bytes": (output / name).stat().st_size, "sha256": sha256(output / name)} for name in names},
    }
    _write_json(output / "manifest.json", manifest)
    return manifest


def run_phase2(phase1_root: Path, output: Path) -> tuple[dict, dict]:
    rows, phase1 = load_phase1_dataset(phase1_root)
    model = fit_residual_logit(rows)
    score_residual(rows, model)
    report = build_report(rows, phase1, model)
    manifest = write_artifacts(output, rows, model, report)
    return report, manifest
