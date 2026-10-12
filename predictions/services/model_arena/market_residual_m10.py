"""M10R research estimator with a fixed market logit offset."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

import numpy as np
from scipy.optimize import minimize
from scipy.special import expit, logit
from sklearn.metrics import brier_score_loss, log_loss, roc_auc_score
from sklearn.preprocessing import StandardScaler

from predictions.services.model_arena.candidate_scorer_m7 import RICH_FEATURES, rich_vector


FEATURE_NAMES = (
    "odds", "market_rank", "is_market_favorite",
    "outcome_H", "outcome_D", "outcome_A",
    "m2b_probability", "m3b_probability", "m4_probability",
    "m5_probability", "m6_probability",
    "fp3_avg_probability", "rich_avg_probability", "all5_avg_probability",
    "fp3_probability_std", "fp3_probability_range",
    "five_model_probability_std", "five_model_probability_range",
    "m5_m6_abs_gap",
    "m2b_market_edge", "m3b_market_edge", "m4_market_edge",
    "m5_market_edge", "m6_market_edge",
    "fp3_market_edge", "rich_market_edge", "all5_market_edge",
    "rich_fp3_gap",
)
FEATURE_INDICES = tuple(RICH_FEATURES.index(name) for name in FEATURE_NAMES)
MARKET_EPS = 1e-6
L2_LAMBDA = 1.0
THRESHOLDS = (0.0, 0.02, 0.05, 0.10)
OUTCOME_ORDER = {"H": 0, "D": 1, "A": 2}
ODDS_BINS = (
    ("1.40-1.59", 1.40, 1.60), ("1.60-1.79", 1.60, 1.80),
    ("1.80-1.99", 1.80, 2.00), ("2.00-2.24", 2.00, 2.25),
    ("2.25-2.49", 2.25, 2.50), ("2.50-2.74", 2.50, 2.75),
    ("2.75-3.00", 2.75, 3.001),
)
CORRECTION_BINS = (
    ("<=-0.50", -np.inf, -0.50),
    ("-0.50..-0.25", -0.50, -0.25),
    ("-0.25..0", -0.25, 0.0),
    ("0..+0.25", 0.0, 0.25),
    ("+0.25..+0.50", 0.25, 0.50),
    (">=+0.50", 0.50, np.inf),
)


def feature_vector(row):
    """Exact ordered subset of the frozen M7R football/market features."""
    values = rich_vector(row)[list(FEATURE_INDICES)]
    if len(values) != len(FEATURE_NAMES) or not np.all(np.isfinite(values)):
        raise ValueError("Non-finite or mismatched M10R feature vector")
    return values


def market_logit(probabilities, eps=MARKET_EPS):
    values = np.asarray(probabilities, dtype=float)
    if not np.all(np.isfinite(values)) or np.any((values < 0) | (values > 1)):
        raise ValueError("Invalid market probability")
    return logit(np.clip(values, eps, 1 - eps))


def sigmoid(values):
    return expit(values)


@dataclass
class MarketResidualModel:
    scaler: StandardScaler
    coefficients: np.ndarray
    intercept: float
    feature_names: tuple
    market_eps: float
    regularization_lambda: float
    optimizer: dict

    def correction(self, rows):
        x = np.asarray([feature_vector(row) for row in rows], dtype=float)
        if x.size == 0:
            return np.empty(0, dtype=float)
        if len(self.coefficients) != x.shape[1] or tuple(self.feature_names) != FEATURE_NAMES:
            raise ValueError("M10R feature schema mismatch")
        return self.intercept + self.scaler.transform(x) @ self.coefficients

    def predict_proba(self, rows):
        offset = market_logit([row["market_probability"] for row in rows], self.market_eps)
        return sigmoid(offset + self.correction(rows))


def fit_model(rows):
    x = np.asarray([feature_vector(row) for row in rows], dtype=float)
    y = np.asarray([int(bool(row["hit"])) for row in rows], dtype=float)
    if not len(rows) or len(np.unique(y)) != 2:
        raise ValueError("Empty or single-class M10R training set")
    scaler = StandardScaler().fit(x)
    xs = scaler.transform(x)
    offset = market_logit([row["market_probability"] for row in rows])

    def objective(parameters):
        intercept, beta = parameters[0], parameters[1:]
        z = offset + intercept + xs @ beta
        error = expit(z) - y
        value = np.sum(np.logaddexp(0, z) - y * z) + 0.5 * L2_LAMBDA * beta @ beta
        gradient = np.concatenate(([np.sum(error)], xs.T @ error + L2_LAMBDA * beta))
        return float(value), gradient

    result = minimize(objective, np.zeros(x.shape[1] + 1), jac=True,
                      method="L-BFGS-B", options={"maxiter": 5000, "ftol": 1e-12, "gtol": 1e-8})
    if not result.success:
        raise RuntimeError(f"M10R optimizer did not converge: {result.message}")
    optimizer = dict(method="L-BFGS-B", success=bool(result.success),
                     iterations=int(result.nit), objective=float(result.fun),
                     message=str(result.message), maxiter=5000, ftol=1e-12, gtol=1e-8,
                     objective_definition="sum negative log likelihood + 0.5 * lambda * sum(beta^2); intercept unpenalized")
    return MarketResidualModel(scaler, np.asarray(result.x[1:], dtype=float),
                               float(result.x[0]), FEATURE_NAMES, MARKET_EPS,
                               L2_LAMBDA, optimizer)


def probability_metrics(rows, probabilities):
    y = np.asarray([int(bool(row["hit"])) for row in rows], dtype=int)
    p = np.asarray(probabilities, dtype=float)
    if not len(y) or len(y) != len(p) or not np.all(np.isfinite(p)):
        raise ValueError("Invalid probability metric input")
    p = np.clip(p, 1e-9, 1 - 1e-9)
    return dict(n=len(y), actual_hit_rate=float(np.mean(y)),
                mean_predicted_probability=float(np.mean(p)),
                calibration_gap=float(np.mean(y) - np.mean(p)),
                logloss=float(log_loss(y, p, labels=[0, 1])),
                brier=float(brier_score_loss(y, p)),
                roc_auc=float(roc_auc_score(y, p)) if len(np.unique(y)) == 2 else None)


def top_one(rows, probability_key):
    groups = defaultdict(list)
    for row in rows:
        probability = float(row[probability_key])
        ev = probability * float(row["odds"]) - 1
        groups[int(row["match_id"])].append((row, probability, ev))
    selected = []
    for candidates in groups.values():
        candidates.sort(key=lambda item: (-item[2], -item[1], OUTCOME_ORDER[item[0]["outcome_key"]]))
        selected.append(candidates[0][0])
    selected.sort(key=lambda row: (row["kickoff"], int(row["match_id"])))
    return selected


def selection_summaries(top_rows, probability_key, all_rows):
    days = sorted({datetime.fromisoformat(row["kickoff"]).astimezone(
        ZoneInfo("Europe/Kyiv")).date().isoformat() for row in all_rows})
    output = {}
    for threshold in THRESHOLDS:
        picks = [row for row in top_rows if row[probability_key] * row["odds"] - 1 >= threshold]
        n = len(picks)
        counts = {day: 0 for day in days}
        for row in picks:
            day = datetime.fromisoformat(row["kickoff"]).astimezone(
                ZoneInfo("Europe/Kyiv")).date().isoformat()
            counts[day] += 1
        profit = sum(float(row["odds"]) - 1 if row["hit"] else -1 for row in picks)
        output[f"{threshold:.2f}"] = dict(
            n=n, hit_rate=sum(int(bool(row["hit"])) for row in picks) / n if n else None,
            average_odds=float(np.mean([row["odds"] for row in picks])) if n else None,
            mean_probability=float(np.mean([row[probability_key] for row in picks])) if n else None,
            mean_predicted_ev=float(np.mean([row[probability_key] * row["odds"] - 1 for row in picks])) if n else None,
            profit_units=profit, roi=profit / n if n else None,
            daily_availability=dict(calendar_days=len(days),
                days_with_at_least_1_pick=sum(count > 0 for count in counts.values()),
                median_picks_per_day=float(np.median(list(counts.values()))),
                min_picks_per_day=min(counts.values()), max_picks_per_day=max(counts.values())),
        )
    return output


def residual_analysis(rows):
    corrections = np.asarray([row["m10_logit_correction"] for row in rows], dtype=float)
    stats = dict(mean=float(np.mean(corrections)), median=float(np.median(corrections)),
                 std=float(np.std(corrections)),
                 **{f"p{q:02d}": float(np.percentile(corrections, q)) for q in (5, 25, 75, 95)})

    def group(items):
        if not items:
            return dict(n=0, mean_correction=None, median_correction=None)
        values = [row["m10_logit_correction"] for row in items]
        return dict(n=len(items), mean_correction=float(np.mean(values)),
                    median_correction=float(np.median(values)))

    outcomes = {key: group([row for row in rows if row["outcome_key"] == key])
                for key in ("H", "D", "A")}
    odds = {label: group([row for row in rows if low <= row["odds"] < high])
            for label, low, high in ODDS_BINS}
    calibration = {}
    for label, low, high in CORRECTION_BINS:
        items = [row for row in rows if low <= row["m10_logit_correction"] < high]
        calibration[label] = (dict(n=len(items), hit_rate=float(np.mean([row["hit"] for row in items])),
            market_mean_probability=float(np.mean([row["market_probability"] for row in items])),
            m10_mean_probability=float(np.mean([row["m10r_probability"] for row in items])),
            m10_logloss=probability_metrics(items, [row["m10r_probability"] for row in items])["logloss"],
            market_logloss=probability_metrics(items, [row["market_probability"] for row in items])["logloss"])
            if items else dict(n=0, hit_rate=None, market_mean_probability=None,
                               m10_mean_probability=None, m10_logloss=None, market_logloss=None))
    return dict(distribution=stats, outcome=outcomes, odds=odds, correction_calibration=calibration)
