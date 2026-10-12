"""M17 Phase 1: leakage-safe candidate correctness meta modelling.

The module is deliberately research-only.  Its historical source is the
immutable HIST1/HIST2 cohort, never a prospective JSONL ledger.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timezone
import gzip
import hashlib
import io
import json
from pathlib import Path
from statistics import median
from zoneinfo import ZoneInfo

import joblib
import numpy as np
import pandas as pd
import sklearn
from sklearn.compose import ColumnTransformer
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import accuracy_score, brier_score_loss, log_loss, roc_auc_score
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder, OrdinalEncoder, StandardScaler

from football.research.exp1 import extract_features as hist2_features
from football.research.exp1 import feature_schema as hist2_feature_schema


VERSION = "meta_controller_m17_v1"
RANDOM_SEED = 20260921
KYIV = ZoneInfo("Europe/Kyiv")
EPS = 1e-9

TRAIN_START = datetime(2023, 1, 1, tzinfo=timezone.utc)
VALIDATION_START = datetime(2025, 1, 1, tzinfo=timezone.utc)
HOLDOUT_START = datetime(2026, 1, 1, tzinfo=timezone.utc)
HOLDOUT_END = datetime(2026, 9, 1, tzinfo=timezone.utc)

INCLUDED_MARKETS = ("1X2", "OU25")
EXCLUDED_MARKETS = {
    "BTTS": "Frozen HIST1/HIST2 source has no clean bookmaker BTTS closing rows.",
    "DOUBLE_CHANCE": "Frozen HIST1/HIST2 source has no clean bookmaker Double Chance closing rows.",
}
MARKET_OUTCOMES = {
    "1X2": ("H", "D", "A"),
    "OU25": ("OVER", "UNDER"),
}
SOURCE_MODELS = {
    "1X2": "HIST2_ANNUAL_OOT_LOGIT_1X2",
    "OU25": "HIST2_ANNUAL_OOT_LOGIT_OU25",
}
FAMILY_ORDER = {name: index for index, name in enumerate(INCLUDED_MARKETS)}
OUTCOME_ORDER = {
    "H": 0, "D": 1, "A": 2,
    "OVER": 0, "UNDER": 1,
}

NUMERIC_FEATURES = (
    "source_model_probability",
    "market_probability",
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
CATEGORICAL_FEATURES = (
    "market_family",
    "outcome",
    "league_identity",
    "source_model_identity",
    "source_timing_class",
)
FEATURES = NUMERIC_FEATURES + CATEGORICAL_FEATURES
FORBIDDEN_MODEL_COLUMNS = frozenset((
    "hit", "actual_outcome", "home_goals", "away_goals", "result",
    "profit", "split", "kickoff", "match_id", "candidate_id",
))


def sha256(path: Path | str) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def canonical_json(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def object_digest(value) -> str:
    return hashlib.sha256(canonical_json(value).encode()).hexdigest()


def split_name(kickoff: str | datetime) -> str | None:
    value = datetime.fromisoformat(kickoff) if isinstance(kickoff, str) else kickoff
    if value.tzinfo is None:
        raise ValueError("M17 requires timezone-aware kickoff")
    if TRAIN_START <= value < VALIDATION_START:
        return "TRAIN"
    if VALIDATION_START <= value < HOLDOUT_START:
        return "VALIDATION"
    if HOLDOUT_START <= value < HOLDOUT_END:
        return "ARCHIVE_HOLDOUT"
    return None


def candidate_identity(row: dict) -> str:
    return f"{int(row['match_id'])}|{row['kickoff']}|{row['market_family']}|{row['outcome']}"


def assign_candidate_identities(rows: list[dict]) -> None:
    seen = set()
    for row in rows:
        row["candidate_id"] = candidate_identity(row)
        if row["candidate_id"] in seen:
            raise ValueError(f"Duplicate M17 candidate identity: {row['candidate_id']}")
        seen.add(row["candidate_id"])


def verify_temporal_splits(rows: list[dict]) -> dict:
    match_splits = defaultdict(set)
    kickoff_splits = defaultdict(set)
    post_kickoff_sources = 0
    for row in rows:
        expected = split_name(row["kickoff"])
        if expected != row.get("split"):
            raise ValueError("M17 split does not match frozen temporal boundary")
        match_splits[int(row["match_id"])].add(row["split"])
        kickoff_splits[row["kickoff"]].add(row["split"])
        captured = row.get("source_captured_at")
        if captured is not None and datetime.fromisoformat(captured) >= datetime.fromisoformat(row["kickoff"]):
            post_kickoff_sources += 1
        fit_end = row.get("source_fit_end_exclusive")
        if fit_end is not None:
            kickoff = datetime.fromisoformat(row["kickoff"])
            annual_boundary = datetime(kickoff.year, 1, 1, tzinfo=timezone.utc)
            if datetime.fromisoformat(fit_end) > annual_boundary:
                raise ValueError("In-sample or future base-model fit boundary detected")
    if any(len(value) != 1 for value in match_splits.values()):
        raise ValueError("A match crosses M17 temporal splits")
    if any(len(value) != 1 for value in kickoff_splits.values()):
        raise ValueError("A same-kickoff group crosses M17 temporal splits")
    if post_kickoff_sources:
        raise ValueError("Post-kickoff M17 source rows detected")
    return {
        "candidate_identities_unique": True,
        "match_split_isolation": True,
        "same_kickoff_split_isolation": True,
        "post_kickoff_source_rows": 0,
        "source_capture_policy": (
            "HIST1 clean BOOKMAKER CLOSING; exact capture timestamp unavailable "
            "and never fabricated"
        ),
    }


def _verify_frozen_artifact(path: Path, manifest_path: Path) -> str:
    manifest = json.loads(manifest_path.read_text())
    expected = manifest.get("artifacts", {}).get(path.name, {}).get("sha256")
    actual = sha256(path)
    if not expected or actual != expected:
        raise ValueError(f"Frozen source hash mismatch: {path}")
    return actual


def _market_consensus(observations: list[dict], outcomes: tuple[str, ...]) -> tuple[dict, dict]:
    if not observations:
        raise ValueError("Cannot build empty historical market consensus")
    if any(len(row["decimal_odds"]) != len(outcomes) for row in observations):
        raise ValueError("Historical market outcome width mismatch")
    fair_components = []
    raw_components = []
    for row in sorted(observations, key=lambda item: item["identity"]):
        odds = np.asarray(row["decimal_odds"], dtype=float)
        if not np.all(np.isfinite(odds)) or np.any(odds <= 1.0):
            raise ValueError("Invalid historical bookmaker odds")
        implied = 1.0 / odds
        fair_components.append(implied / implied.sum())
        raw_components.append(odds)
    fair = np.asarray([median(values) for values in zip(*fair_components)], dtype=float)
    fair /= fair.sum()
    representative_odds = np.asarray([median(values) for values in zip(*raw_components)], dtype=float)
    return (
        {outcome: float(fair[index]) for index, outcome in enumerate(outcomes)},
        {outcome: float(representative_odds[index]) for index, outcome in enumerate(outcomes)},
    )


def load_hist1_markets(cohort_path: Path, wanted_ids: set[int]) -> dict[int, dict]:
    """Load only clean bookmaker closing 1X2/OU25 rows for HIST2 targets."""
    result = {}
    with gzip.open(cohort_path, "rt", encoding="utf-8") as stream:
        for line in stream:
            source = json.loads(line)
            matching = source.get("matching") or {}
            if not matching.get("accepted"):
                continue
            match_id = int(matching["internal_match_id"])
            if match_id not in wanted_ids:
                continue
            markets = defaultdict(list)
            for observation in source.get("observations", ()):
                if (
                    observation.get("clean") is True
                    and observation.get("identity_kind") == "BOOKMAKER"
                    and observation.get("temporal_class") == "CLOSING"
                    and observation.get("market") in INCLUDED_MARKETS
                    and observation.get("captured_at") is None
                    and observation.get("source_capture_timestamp") is None
                ):
                    markets[observation["market"]].append(observation)
            result_row = source.get("result_target_only") or {}
            if not markets or not {"home", "away", "label"} <= set(result_row):
                continue
            normalized = {}
            for family, observations in markets.items():
                probabilities, odds = _market_consensus(observations, MARKET_OUTCOMES[family])
                normalized[family] = {
                    "market_probability": probabilities,
                    "bookmaker_odds": odds,
                    "bookmaker_count": len(observations),
                }
            result[match_id] = {
                "markets": normalized,
                "home_goals": int(result_row["home"]),
                "away_goals": int(result_row["away"]),
                "label": str(result_row["label"]),
            }
    return result


def load_hist2_rows(matrix_path: Path) -> list[dict]:
    rows = []
    with gzip.open(matrix_path, "rt", encoding="utf-8") as stream:
        for line in stream:
            row = json.loads(line)
            if row.get("historical_cohort_type") != "HIST_MARKET_CLOSING":
                raise ValueError("M17 requires HIST_MARKET_CLOSING rows")
            if row.get("source_market_timing_class") != "CLOSING":
                raise ValueError("M17 HIST2 timing class changed")
            if row.get("target_statistics_exposed") or row.get("target_lineups_exposed") or row.get("target_injuries_exposed"):
                raise ValueError("Unsafe HIST2 target information exposed")
            if row.get("football_features", {}).get("feature_time_rule") != "prior_match.kickoff < target.kickoff":
                raise ValueError("Unsafe HIST2 feature time rule")
            rows.append(row)
    rows.sort(key=lambda row: (row["target_kickoff"], int(row["target_match_id"])))
    return rows


def _actual_outcome(family: str, source: dict) -> str:
    if family == "1X2":
        return {"HOME": "H", "DRAW": "D", "AWAY": "A"}[source["label"]]
    if family == "OU25":
        return "OVER" if source["home_goals"] + source["away_goals"] > 2.5 else "UNDER"
    raise ValueError(f"Unsupported M17 family: {family}")


def build_source_predictions(hist2_rows: list[dict], hist1: dict[int, dict]) -> dict[tuple[int, str], dict]:
    """Annual expanding-window base predictions; each target is out-of-time."""
    usable = [row for row in hist2_rows if int(row["target_match_id"]) in hist1]
    schema_width = len(hist2_feature_schema())
    x_all = np.asarray([hist2_features(row) for row in usable], dtype=float)
    if x_all.shape != (len(usable), schema_width):
        raise ValueError("Unexpected HIST2 football feature matrix shape")
    kickoffs = np.asarray([datetime.fromisoformat(row["target_kickoff"]) for row in usable], dtype=object)
    result = {}
    for year in (2023, 2024, 2025, 2026):
        boundary = datetime(year, 1, 1, tzinfo=timezone.utc)
        end = datetime(year + 1, 1, 1, tzinfo=timezone.utc)
        train_index = np.asarray([value < boundary for value in kickoffs])
        predict_index = np.asarray([boundary <= value < end and value < HOLDOUT_END for value in kickoffs])
        if not train_index.any() or not predict_index.any():
            continue
        train_positions = np.flatnonzero(train_index)
        predict_positions = np.flatnonzero(predict_index)
        for family in INCLUDED_MARKETS:
            family_train_positions = np.asarray([
                position for position in train_positions
                if family in hist1[int(usable[position]["target_match_id"])]["markets"]
            ], dtype=int)
            family_predict_positions = np.asarray([
                position for position in predict_positions
                if family in hist1[int(usable[position]["target_match_id"])]["markets"]
            ], dtype=int)
            if not len(family_train_positions) or not len(family_predict_positions):
                continue
            labels = [
                _actual_outcome(family, hist1[int(usable[position]["target_match_id"])])
                for position in family_train_positions
            ]
            class_order = MARKET_OUTCOMES[family]
            y = np.asarray([class_order.index(value) for value in labels], dtype=int)
            model = Pipeline([
                ("imputer", SimpleImputer(strategy="median", add_indicator=True)),
                ("scaler", StandardScaler()),
                ("classifier", LogisticRegression(
                    C=1.0, solver="lbfgs", max_iter=1000, random_state=RANDOM_SEED,
                )),
            ])
            model.fit(x_all[family_train_positions], y)
            probabilities = model.predict_proba(x_all[family_predict_positions])
            classes = tuple(int(value) for value in model.named_steps["classifier"].classes_)
            if classes != tuple(range(len(class_order))):
                raise ValueError("Annual source model class order changed")
            for position, vector in zip(family_predict_positions, probabilities):
                match_id = int(usable[position]["target_match_id"])
                result[(match_id, family)] = {
                    "probabilities": {outcome: float(vector[index]) for index, outcome in enumerate(class_order)},
                    "source_model_identity": SOURCE_MODELS[family],
                    "source_fit_end_exclusive": boundary.isoformat(),
                    "source_fit_rows": int(len(family_train_positions)),
                }
    return result


def build_meta_dataset(hist2_rows: list[dict], hist1: dict[int, dict], source_predictions: dict) -> list[dict]:
    by_id = {int(row["target_match_id"]): row for row in hist2_rows}
    candidates = []
    for (match_id, family), source in sorted(source_predictions.items()):
        hist2 = by_id[match_id]
        kickoff = hist2["target_kickoff"]
        split = split_name(kickoff)
        if split is None:
            continue
        market_source = hist1[match_id]
        market = market_source["markets"][family]
        actual = _actual_outcome(family, market_source)
        source_values = source["probabilities"]
        market_values = market["market_probability"]
        source_order = sorted(source_values, key=lambda outcome: (-source_values[outcome], OUTCOME_ORDER[outcome]))
        market_order = sorted(market_values, key=lambda outcome: (-market_values[outcome], OUTCOME_ORDER[outcome]))
        for outcome in MARKET_OUTCOMES[family]:
            source_probability = float(source_values[outcome])
            market_probability = float(market_values[outcome])
            odds = float(market["bookmaker_odds"][outcome])
            source_rank = source_order.index(outcome) + 1
            market_rank = market_order.index(outcome) + 1
            candidates.append({
                "match_id": match_id,
                "kickoff": kickoff,
                "local_date": datetime.fromisoformat(kickoff).astimezone(KYIV).date().isoformat(),
                "split": split,
                "market_family": family,
                "outcome": outcome,
                "hit": int(outcome == actual),
                "source_model_probability": source_probability,
                "market_probability": market_probability,
                "probability_minus_market": source_probability - market_probability,
                "abs_probability_minus_market": abs(source_probability - market_probability),
                "bookmaker_odds": odds,
                "implied_probability": 1.0 / odds,
                "estimated_ev": source_probability * odds - 1.0,
                "bookmaker_count": int(market["bookmaker_count"]),
                "league_identity": f"{hist2['country']}:{hist2['division']}",
                "source_model_identity": source["source_model_identity"],
                "source_timing_class": "HIST_MARKET_CLOSING_CAPTURE_TIME_UNAVAILABLE",
                "source_captured_at": None,
                "source_fit_end_exclusive": source["source_fit_end_exclusive"],
                "source_fit_rows": source["source_fit_rows"],
                "source_rank": source_rank,
                "market_rank": market_rank,
                "rank_gap": source_rank - market_rank,
                "top_outcome_agreement": int(source_order[0] == market_order[0]),
            })
    candidates.sort(key=lambda row: (
        row["kickoff"], int(row["match_id"]), FAMILY_ORDER[row["market_family"]], OUTCOME_ORDER[row["outcome"]],
    ))
    assign_candidate_identities(candidates)
    verify_temporal_splits(candidates)
    return candidates


def feature_records(rows: list[dict]) -> list[dict]:
    if FORBIDDEN_MODEL_COLUMNS & set(FEATURES):
        raise ValueError("M17 feature allowlist contains target/result columns")
    records = []
    for row in rows:
        record = {name: row[name] for name in FEATURES}
        if set(record) != set(FEATURES):
            raise ValueError("M17 feature matrix schema mismatch")
        records.append(record)
    return records


def model_definitions() -> dict[str, Pipeline]:
    numeric_logit = Pipeline([
        ("imputer", SimpleImputer(strategy="median")),
        ("scaler", StandardScaler()),
    ])
    categorical_logit = Pipeline([
        ("imputer", SimpleImputer(strategy="most_frequent")),
        ("one_hot", OneHotEncoder(handle_unknown="ignore")),
    ])
    logit = Pipeline([
        ("features", ColumnTransformer([
            ("numeric", numeric_logit, list(NUMERIC_FEATURES)),
            ("categorical", categorical_logit, list(CATEGORICAL_FEATURES)),
        ])),
        ("classifier", LogisticRegression(
            C=1.0, solver="liblinear", max_iter=1000,
            random_state=RANDOM_SEED,
        )),
    ])
    numeric_hgb = Pipeline([("imputer", SimpleImputer(strategy="median"))])
    categorical_hgb = Pipeline([
        ("imputer", SimpleImputer(strategy="most_frequent")),
        ("ordinal", OrdinalEncoder(handle_unknown="use_encoded_value", unknown_value=-1)),
    ])
    hgb = Pipeline([
        ("features", ColumnTransformer([
            ("numeric", numeric_hgb, list(NUMERIC_FEATURES)),
            ("categorical", categorical_hgb, list(CATEGORICAL_FEATURES)),
        ], sparse_threshold=0.0)),
        ("classifier", HistGradientBoostingClassifier(
            learning_rate=0.05, max_iter=100, max_leaf_nodes=15,
            min_samples_leaf=30, l2_regularization=1.0,
            random_state=RANDOM_SEED,
        )),
    ])
    return {"M17B_LOGIT": logit, "M17C_HGB": hgb}


def fit_meta_models(rows: list[dict]) -> dict[str, Pipeline]:
    train = [row for row in rows if row["split"] == "TRAIN"]
    if not train or len({row["hit"] for row in train}) != 2:
        raise ValueError("M17 TRAIN is empty or single-class")
    x = pd.DataFrame.from_records(feature_records(train), columns=FEATURES)
    y = np.asarray([row["hit"] for row in train], dtype=int)
    models = model_definitions()
    for model in models.values():
        model.fit(x, y)
        model.m17_fit_splits_ = ("TRAIN",)
        model.m17_fit_rows_ = len(train)
        model.m17_archive_holdout_fit_rows_ = 0
    return models


def score_meta_models(rows: list[dict], models: dict[str, Pipeline]) -> None:
    x = pd.DataFrame.from_records(feature_records(rows), columns=FEATURES)
    for name, model in models.items():
        probabilities = model.predict_proba(x)[:, 1]
        for row, probability in zip(rows, probabilities):
            row[name.lower() + "_probability"] = float(probability)


def probability_quality(rows: list[dict], probability_key: str) -> dict:
    if not rows:
        return {key: None for key in (
            "n", "hit_rate", "mean_probability", "calibration_gap", "log_loss", "brier", "roc_auc", "accuracy",
        )}
    y = np.asarray([row["hit"] for row in rows], dtype=int)
    p = np.clip(np.asarray([row[probability_key] for row in rows], dtype=float), EPS, 1.0 - EPS)
    return {
        "n": len(rows),
        "hit_rate": float(y.mean()),
        "mean_probability": float(p.mean()),
        "calibration_gap": float(y.mean() - p.mean()),
        "log_loss": float(log_loss(y, p, labels=[0, 1])),
        "brier": float(brier_score_loss(y, p)),
        "roc_auc": float(roc_auc_score(y, p)) if len(np.unique(y)) == 2 else None,
        "accuracy": float(accuracy_score(y, p >= 0.5)),
    }


PROBABILITY_KEYS = {
    "MARKET": "market_probability",
    "SOURCE_MODEL": "source_model_probability",
    "M17B_LOGIT": "m17b_logit_probability",
    "M17C_HGB": "m17c_hgb_probability",
}


def quality_tables(rows: list[dict]) -> dict:
    result = {}
    for split in ("VALIDATION", "ARCHIVE_HOLDOUT"):
        selected = [row for row in rows if row["split"] == split]
        result[split] = {
            name: probability_quality(selected, key)
            for name, key in PROBABILITY_KEYS.items()
        }
    return result


def odds_gate(row: dict) -> bool:
    return 1.40 <= float(row["bookmaker_odds"]) < 2.50


def _rank_key(row: dict, probability_key: str):
    probability = float(row[probability_key])
    return (
        -probability,
        -(probability * float(row["bookmaker_odds"]) - 1.0),
        int(row["match_id"]),
        FAMILY_ORDER[row["market_family"]],
        OUTCOME_ORDER[row["outcome"]],
        row["candidate_id"],
    )


def one_pick_per_match(rows: list[dict], probability_key: str) -> list[dict]:
    grouped = defaultdict(list)
    for row in rows:
        if odds_gate(row):
            grouped[int(row["match_id"])].append(row)
    selected = [sorted(items, key=lambda row: _rank_key(row, probability_key))[0] for items in grouped.values()]
    return sorted(selected, key=lambda row: (row["local_date"],) + _rank_key(row, probability_key))


def daily_top_k(rows: list[dict], probability_key: str, k: int) -> list[dict]:
    per_match = one_pick_per_match(rows, probability_key)
    by_day = defaultdict(list)
    for row in per_match:
        by_day[row["local_date"]].append(row)
    selected = []
    for day in sorted(by_day):
        selected.extend(sorted(by_day[day], key=lambda row: _rank_key(row, probability_key))[:k])
    return selected


def selection_metrics(picks: list[dict], probability_key: str, k: int) -> dict:
    if not picks:
        return {
            "selections": 0, "settled_n": 0, "accuracy": None, "average_probability": None,
            "calibration": None, "average_odds": None, "flat_stake_profit": 0.0, "roi": None,
            "full_days": 0, "weakest_probability": None, "market_composition": {},
        }
    hits = np.asarray([row["hit"] for row in picks], dtype=float)
    probabilities = np.asarray([row[probability_key] for row in picks], dtype=float)
    odds = np.asarray([row["bookmaker_odds"] for row in picks], dtype=float)
    profits = np.where(hits == 1, odds - 1.0, -1.0)
    day_counts = Counter(row["local_date"] for row in picks)
    weakest = []
    for day in sorted(day_counts):
        weakest.append(min(row[probability_key] for row in picks if row["local_date"] == day))
    return {
        "selections": len(picks),
        "settled_n": len(picks),
        "accuracy": float(hits.mean()),
        "average_probability": float(probabilities.mean()),
        "calibration": float(hits.mean() - probabilities.mean()),
        "average_odds": float(odds.mean()),
        "flat_stake_profit": float(profits.sum()),
        "roi": float(profits.mean()),
        "full_days": sum(count >= k for count in day_counts.values()),
        "weakest_probability": float(np.mean(weakest)),
        "market_composition": dict(sorted(Counter(row["market_family"] for row in picks).items())),
    }


def replacement_metrics(source_picks: list[dict], meta_picks: list[dict], meta_key: str) -> dict:
    source_by_id = {row["candidate_id"]: row for row in source_picks}
    meta_by_id = {row["candidate_id"]: row for row in meta_picks}
    entered = [meta_by_id[key] for key in sorted(meta_by_id.keys() - source_by_id.keys())]
    displaced = [source_by_id[key] for key in sorted(source_by_id.keys() - meta_by_id.keys())]
    source_mean = np.mean([row["source_model_probability"] for row in source_picks]) if source_picks else None
    meta_mean = np.mean([row[meta_key] for row in meta_picks]) if meta_picks else None
    def weakest(picks, key):
        per_day = defaultdict(list)
        for row in picks:
            per_day[row["local_date"]].append(row[key])
        return float(np.mean([min(values) for values in per_day.values()])) if per_day else None
    source_weakest = weakest(source_picks, "source_model_probability")
    meta_weakest = weakest(meta_picks, meta_key)
    return {
        "picks_changed": len(entered),
        "entered_market_families": dict(sorted(Counter(row["market_family"] for row in entered).items())),
        "displaced_market_families": dict(sorted(Counter(row["market_family"] for row in displaced).items())),
        "changed_meta_accuracy": float(np.mean([row["hit"] for row in entered])) if entered else None,
        "changed_source_accuracy": float(np.mean([row["hit"] for row in displaced])) if displaced else None,
        "wins_gained": sum(row["hit"] for row in entered),
        "wins_lost": sum(row["hit"] for row in displaced),
        "net_correct_picks": sum(row["hit"] for row in entered) - sum(row["hit"] for row in displaced),
        "mean_probability_uplift": float(meta_mean - source_mean) if meta_mean is not None and source_mean is not None else None,
        "weakest_probability_uplift": float(meta_weakest - source_weakest) if meta_weakest is not None and source_weakest is not None else None,
    }


def simulation(rows: list[dict]) -> tuple[dict, dict]:
    output = {}
    replacements = {}
    for split in ("VALIDATION", "ARCHIVE_HOLDOUT"):
        split_rows = [row for row in rows if row["split"] == split]
        output[split] = {}
        replacements[split] = {"M17B_LOGIT": {}, "M17C_HGB": {}}
        for model_name, probability_key in PROBABILITY_KEYS.items():
            output[split][model_name] = {}
            for k in (1, 3, 5, 10, 20):
                picks = daily_top_k(split_rows, probability_key, k)
                output[split][model_name][str(k)] = selection_metrics(picks, probability_key, k)
        for model_name in ("M17B_LOGIT", "M17C_HGB"):
            key = PROBABILITY_KEYS[model_name]
            for k in (1, 3, 5, 10, 20):
                source_picks = daily_top_k(split_rows, PROBABILITY_KEYS["SOURCE_MODEL"], k)
                meta_picks = daily_top_k(split_rows, key, k)
                replacements[split][model_name][str(k)] = replacement_metrics(source_picks, meta_picks, key)
    return output, replacements


def choose_recommendation(quality: dict, replacements: dict) -> str:
    validation = quality["VALIDATION"]
    holdout = quality["ARCHIVE_HOLDOUT"]
    strong = []
    promising = []
    for name in ("M17B_LOGIT", "M17C_HGB"):
        valid = validation[name]
        archive = holdout[name]
        comparators_valid = (validation["MARKET"], validation["SOURCE_MODEL"])
        comparators_archive = (holdout["MARKET"], holdout["SOURCE_MODEL"])
        strong.append(
            valid["log_loss"] < min(item["log_loss"] for item in comparators_valid)
            and valid["brier"] < min(item["brier"] for item in comparators_valid)
            and archive["log_loss"] < min(item["log_loss"] for item in comparators_archive)
            and archive["brier"] < min(item["brier"] for item in comparators_archive)
            and replacements["ARCHIVE_HOLDOUT"][name]["5"]["net_correct_picks"] >= 0
        )
        promising.append(
            valid["log_loss"] < validation["SOURCE_MODEL"]["log_loss"]
            or archive["log_loss"] < holdout["SOURCE_MODEL"]["log_loss"]
            or replacements["ARCHIVE_HOLDOUT"][name]["5"]["net_correct_picks"] > 0
        )
    if any(strong):
        return "PROMOTE TO PROSPECTIVE SHADOW"
    if any(promising):
        return "RESEARCH PROMISING — DO NOT FREEZE YET"
    return "NO EVIDENCE OF META VALUE"


def build_report(rows: list[dict], source_metadata: dict, models: dict) -> dict:
    leakage = verify_temporal_splits(rows)
    split_counts = {}
    for split in ("TRAIN", "VALIDATION", "ARCHIVE_HOLDOUT"):
        selected = [row for row in rows if row["split"] == split]
        split_counts[split] = {
            "candidate_rows": len(selected),
            "matches": len({row["match_id"] for row in selected}),
            "kickoff_groups": len({row["kickoff"] for row in selected}),
            "market_families": dict(sorted(Counter(row["market_family"] for row in selected).items())),
        }
    quality = quality_tables(rows)
    portfolios, replacements = simulation(rows)
    report = {
        "title": "MAGICSCORE M17 META CONTROLLER — PHASE 1",
        "version": VERSION,
        "dataset": {
            "identity": "match_id + kickoff + market_family + outcome",
            "target": "hit: candidate outcome equals settled final result",
            "included_markets": list(INCLUDED_MARKETS),
            "excluded_markets": EXCLUDED_MARKETS,
            "source": source_metadata,
            "candidate_rows": len(rows),
            "matches": len({row["match_id"] for row in rows}),
            "identity_sha256": object_digest([row["candidate_id"] for row in rows]),
        },
        "splits": split_counts,
        "leakage_checks": {
            **leakage,
            "base_prediction_policy": "annual expanding-window; fit_end_exclusive <= target year start",
            "meta_fit_splits": ["TRAIN"],
            "archive_holdout_fit_rows": sum(getattr(model, "m17_archive_holdout_fit_rows_", -1) for model in models.values()),
            "prospective_ledgers_used": False,
            "rolling_performance_features_used": False,
            "target_or_result_features_used": False,
            "future_odds_used": False,
            "holdout_tuning": False,
        },
        "feature_inventory": {
            "numeric": list(NUMERIC_FEATURES),
            "categorical": list(CATEGORICAL_FEATURES),
            "forbidden_columns": sorted(FORBIDDEN_MODEL_COLUMNS),
            "lead_time": "Exact per-row capture unavailable; no numeric lead-time value fabricated.",
        },
        "probability_quality": quality,
        "daily_cross_market_top_k": portfolios,
        "meta_replacements_vs_source": replacements,
        "replacement_definition": {
            "picks_changed": "meta selected candidate IDs absent from SOURCE Top-K",
            "wins_gained": "correct candidates entering the meta Top-K",
            "wins_lost": "correct SOURCE candidates displaced from the Top-K",
            "mean_probability_uplift": "mean meta score on meta Top-K minus mean SOURCE score on SOURCE Top-K",
            "weakest_probability_uplift": "mean daily weakest meta score minus mean daily weakest SOURCE score",
        },
    }
    report["recommendation"] = choose_recommendation(quality, replacements)
    return report


def _fmt(value, digits=4):
    return "n/a" if value is None else f"{value:.{digits}f}"


def render_report(report: dict) -> str:
    lines = [report["title"], "", "DATASET"]
    dataset = report["dataset"]
    lines += [
        f"Rows: {dataset['candidate_rows']}; matches: {dataset['matches']}",
        f"Included markets: {', '.join(dataset['included_markets'])}",
    ]
    for family, reason in dataset["excluded_markets"].items():
        lines.append(f"Excluded {family}: {reason}")
    lines += ["", "SPLITS"]
    for split, item in report["splits"].items():
        lines.append(f"{split}: rows={item['candidate_rows']} matches={item['matches']} kickoff_groups={item['kickoff_groups']}")
    lines += ["", "LEAKAGE CHECKS", canonical_json(report["leakage_checks"])]
    lines += ["", "FEATURE INVENTORY", "Numeric: " + ", ".join(report["feature_inventory"]["numeric"]),
              "Categorical: " + ", ".join(report["feature_inventory"]["categorical"]),
              "Lead time: " + report["feature_inventory"]["lead_time"]]
    for split, heading in (("VALIDATION", "PROBABILITY QUALITY — VALIDATION"),
                           ("ARCHIVE_HOLDOUT", "PROBABILITY QUALITY — ARCHIVE HOLDOUT")):
        lines += ["", heading, "MODEL             N     HIT  MEAN_P      CAL       LL    BRIER      AUC      ACC"]
        for name, item in report["probability_quality"][split].items():
            lines.append(
                f"{name:<16} {item['n']:5d} {_fmt(item['hit_rate']):>7} {_fmt(item['mean_probability']):>7} "
                f"{_fmt(item['calibration_gap']):>8} {_fmt(item['log_loss'],5):>8} {_fmt(item['brier'],5):>8} "
                f"{_fmt(item['roc_auc']):>8} {_fmt(item['accuracy']):>8}"
            )
    lines += ["", "DAILY CROSS-MARKET TOP-K", "Hard odds gate: 1.40 <= odds < 2.50; max one candidate per match"]
    for split, models in report["daily_cross_market_top_k"].items():
        lines.append(split)
        for model_name, topks in models.items():
            for k, item in topks.items():
                lines.append(
                    f"{model_name} TOP{k}: N={item['selections']} ACC={_fmt(item['accuracy'])} "
                    f"P={_fmt(item['average_probability'])} CAL={_fmt(item['calibration'])} "
                    f"ODDS={_fmt(item['average_odds'],3)} PROFIT={_fmt(item['flat_stake_profit'],2)} "
                    f"ROI={_fmt(item['roi'])} FULL_DAYS={item['full_days']} WEAKEST={_fmt(item['weakest_probability'])}"
                )
    lines += ["", "MARKET COMPOSITION"]
    for split, models in report["daily_cross_market_top_k"].items():
        for model_name, topks in models.items():
            for k in ("3", "5", "10"):
                lines.append(f"{split} {model_name} TOP{k}: {canonical_json(topks[k]['market_composition'])}")
    lines += ["", "META REPLACEMENTS VS SOURCE"]
    lines.append("Definitions: " + canonical_json(report["replacement_definition"]))
    for split, models in report["meta_replacements_vs_source"].items():
        for model_name, topks in models.items():
            for k in ("3", "5", "10"):
                lines.append(f"{split} {model_name} TOP{k}: {canonical_json(topks[k])}")
    lines += ["", "RECOMMENDATION", report["recommendation"],
              "No prospective freeze or ledger was created.", ""]
    return "\n".join(lines)


def write_gzip_jsonl(path: Path, rows: list[dict]) -> None:
    with path.open("wb") as raw:
        with gzip.GzipFile(fileobj=raw, mode="wb", filename="", mtime=0, compresslevel=6) as zipped:
            with io.TextIOWrapper(zipped, encoding="utf-8", newline="\n") as stream:
                for row in rows:
                    stream.write(canonical_json(row) + "\n")


def write_artifacts(output: Path, rows: list[dict], models: dict, report: dict, source_metadata: dict) -> dict:
    output.mkdir(parents=True, exist_ok=False)
    write_gzip_jsonl(output / "meta_dataset.jsonl.gz", rows)
    joblib.dump(models["M17B_LOGIT"], output / "m17b_logit.joblib", compress=3)
    joblib.dump(models["M17C_HGB"], output / "m17c_hgb.joblib", compress=3)
    (output / "feature_list.json").write_text(json.dumps({
        "numeric": list(NUMERIC_FEATURES), "categorical": list(CATEGORICAL_FEATURES),
        "target": "hit", "forbidden": sorted(FORBIDDEN_MODEL_COLUMNS),
    }, indent=2, sort_keys=True) + "\n")
    (output / "split_counts.json").write_text(json.dumps(report["splits"], indent=2, sort_keys=True) + "\n")
    (output / "report.json").write_text(json.dumps(report, indent=2, sort_keys=True, allow_nan=False) + "\n")
    (output / "report.txt").write_text(render_report(report))
    reproducibility = {
        "version": VERSION,
        "random_seed": RANDOM_SEED,
        "command": "python manage.py run_magicscore_meta_controller_m17",
        "python": __import__("platform").python_version(),
        "numpy": np.__version__,
        "scikit_learn": sklearn.__version__,
        "joblib": joblib.__version__,
        "source": source_metadata,
        "prospective_sources": [],
        "hyperparameter_search": False,
        "archive_holdout_tuning": False,
    }
    (output / "reproducibility.json").write_text(json.dumps(reproducibility, indent=2, sort_keys=True) + "\n")
    artifact_names = (
        "meta_dataset.jsonl.gz", "m17b_logit.joblib", "m17c_hgb.joblib",
        "feature_list.json", "split_counts.json", "report.json", "report.txt", "reproducibility.json",
    )
    manifest = {
        "version": VERSION,
        "research_only": True,
        "prospective_freeze_created": False,
        "prospective_ledger_created": False,
        "artifacts": {
            name: {"bytes": (output / name).stat().st_size, "sha256": sha256(output / name)}
            for name in artifact_names
        },
    }
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    return manifest


def run_phase1(hist1_path: Path, hist2_path: Path, output: Path) -> tuple[dict, dict]:
    hist1_manifest = hist1_path.parent / "manifest.json"
    hist2_manifest = hist2_path.parent / "manifest.json"
    hist1_hash = _verify_frozen_artifact(hist1_path, hist1_manifest)
    hist2_hash = _verify_frozen_artifact(hist2_path, hist2_manifest)
    rows = load_hist2_rows(hist2_path)
    wanted_ids = {int(row["target_match_id"]) for row in rows}
    hist1 = load_hist1_markets(hist1_path, wanted_ids)
    source_predictions = build_source_predictions(rows, hist1)
    candidates = build_meta_dataset(rows, hist1, source_predictions)
    models = fit_meta_models(candidates)
    score_meta_models(candidates, models)
    source_metadata = {
        "hist1_path": str(hist1_path), "hist1_sha256": hist1_hash,
        "hist2_path": str(hist2_path), "hist2_sha256": hist2_hash,
        "hist1_market_policy": "clean BOOKMAKER CLOSING only; median raw odds; component-median no-vig",
        "hist2_feature_policy": "prior_match.kickoff < target.kickoff",
    }
    report = build_report(candidates, source_metadata, models)
    manifest = write_artifacts(output, candidates, models, report, source_metadata)
    return report, manifest
