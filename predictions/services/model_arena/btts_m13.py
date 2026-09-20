"""Isolated BTTS replay, fixed-offset residuals, and descriptive policies."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime
import gzip
import json
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
from scipy.optimize import minimize
from sklearn.preprocessing import StandardScaler

from .market_residual_m10 import market_logit, probability_metrics, sigmoid
from .models.context_features import ContextFeatureState
from .prospective_v2 import sha256
from .replay import iter_kickoff_batches


CUTOFF = "2026-09-15T00:00:00+00:00"
EPS = 1e-6
L2 = 1.0
EV_THRESHOLDS = (0.0, .02, .05, .10)
FLOORS = (.50, .55, .60, .65, .70, .75)
DAILY_FLOORS = (.55, .60, .65, .70)
K_VALUES = (1, 3, 5, 10, 20)
U_FEATURES = (
    "median_odds", "bookmaker_count", "outcome_YES", "outcome_NO",
    "m2b_lambda_home", "m2b_lambda_away", "m2b_lambda_sum", "m2b_lambda_abs_gap",
    "m2b_btts_probability", "m2b_market_edge",
)
R_FEATURES = U_FEATURES + (
    "m6_lambda_home", "m6_lambda_away", "m6_lambda_sum", "m6_lambda_abs_gap",
    "m6_btts_probability", "m6_market_edge", "poisson_btts_avg", "poisson_avg_market_edge",
    "m2b_m6_btts_abs_gap", "lambda_home_gap", "lambda_away_gap",
)
ODDS_BINS = (("1.40-1.59", 1.4, 1.6), ("1.60-1.79", 1.6, 1.8),
             ("1.80-1.99", 1.8, 2), ("2.00-2.24", 2, 2.25),
             ("2.25-2.49", 2.25, 2.5), ("2.50-2.74", 2.5, 2.75),
             ("2.75-3.00", 2.75, 3.0000001))


def btts_poisson(lambda_home, lambda_away):
    lh, la = np.asarray(lambda_home, dtype=float), np.asarray(lambda_away, dtype=float)
    if not np.all(np.isfinite(lh)) or not np.all(np.isfinite(la)) or np.any(lh < 0) or np.any(la < 0):
        raise ValueError("Invalid Poisson lambdas")
    yes = -np.expm1(-lh) * -np.expm1(-la)
    if np.any((yes < 0) | (yes > 1)):
        raise ValueError("Invalid BTTS Poisson probability")
    return yes


def no_vig(yes_odds, no_odds):
    odds = np.asarray([yes_odds, no_odds], dtype=float)
    if not np.all(np.isfinite(odds)) or np.any(odds <= 1):
        raise ValueError("Invalid two-way BTTS odds")
    implied = 1 / odds
    return float(implied[0] / implied.sum()), float(implied[1] / implied.sum())


def btts_result(home_goals, away_goals):
    if home_goals is None or away_goals is None or min(home_goals, away_goals) < 0:
        raise ValueError("Missing final score")
    return "YES" if home_goals > 0 and away_goals > 0 else "NO"


def read_inventory(path, manifest_path):
    path, manifest_path = Path(path), Path(manifest_path)
    manifest = json.loads(manifest_path.read_text())
    if manifest.get("experiment") != "market_universe_audit_v1" or manifest.get("source_model") != "predictions.ApiFootballOddsSnapshot.raw_data":
        raise ValueError("Market audit manifest schema mismatch")
    if sha256(path) != manifest["artifact_sha256"]["normalized_market_inventory.jsonl.gz"]:
        raise ValueError("Market audit inventory hash mismatch")
    if sha256(manifest_path.parent / "market_universe_audit.json") != manifest["artifact_sha256"]["market_universe_audit.json"]:
        raise ValueError("Market audit report hash mismatch")
    with gzip.open(path, "rt", encoding="utf-8") as stream:
        rows = [json.loads(line) for line in stream if line.strip()]
    return [row for row in rows if row.get("market_family") == "BTTS" and row.get("phase") == "historical"
            and row.get("pre_match_valid") is True], manifest


def write_gzip_jsonl(path, rows):
    with Path(path).open("wb") as stream:
        with gzip.GzipFile(filename="", mode="wb", fileobj=stream, mtime=0) as compressed:
            for row in rows:
                compressed.write((json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n").encode())


def replay_feature_rows(targets, selected_match_ids, rich_state):
    """Build all features at one kickoff before any result updates state."""
    features = {}
    for _, batch in iter_kickoff_batches(targets):
        prepared = []
        for target in batch:
            if target.match_id not in selected_match_ids:
                continue
            fp3 = ContextFeatureState.build(rich_state, target)
            rich = rich_state.build(target) if rich_state.is_eligible(target) else None
            prepared.append((target, fp3, rich))
        for target, fp3, rich in prepared:
            features[target.match_id] = (target, fp3, rich)
        for target in batch:
            rich_state.update(target)
    return features


def paired_market(rows):
    groups = defaultdict(dict)
    invalid = Counter()
    for row in rows:
        outcome = row["outcome"]
        if outcome not in ("YES", "NO") or row["line"] is not None:
            invalid["unexpected_outcome_or_line"] += 1
            continue
        match_id = int(row["match_id"])
        if outcome in groups[match_id]:
            raise ValueError("Duplicate normalized BTTS opportunity")
        groups[match_id][outcome] = row
    complete = {}
    for match_id, pair in sorted(groups.items()):
        if set(pair) != {"YES", "NO"}:
            invalid["incomplete_two_way_matches"] += 1
            continue
        yes, no = pair["YES"], pair["NO"]
        if yes["kickoff"] != no["kickoff"]:
            invalid["inconsistent_kickoff"] += 1
            continue
        p_yes, p_no = no_vig(yes["median_odds"], no["median_odds"])
        complete[match_id] = {"YES": yes, "NO": no, "p_yes": p_yes, "p_no": p_no}
    invalid["btts_matches_with_any_side"] = len(groups)
    invalid["complete_two_way_matches"] = len(complete)
    return complete, dict(invalid)


def in_universe(odds, universe):
    value = float(odds)
    if universe == "PRIMARY":
        return 1.4 <= value < 2.5
    if universe == "SHADOW":
        return 1.4 <= value <= 3.0
    raise ValueError("Unknown BTTS market universe")


def time_split(rows):
    cutoff = datetime.fromisoformat(CUTOFF)
    train = [row for row in rows if datetime.fromisoformat(row["kickoff"]) < cutoff]
    validation = [row for row in rows if datetime.fromisoformat(row["kickoff"]) >= cutoff]
    if {row["match_id"] for row in train} & {row["match_id"] for row in validation}:
        raise ValueError("M13 train/validation match overlap")
    return train, validation


def verify_model_hash(info):
    if sha256(info["path"]) != info["sha256"]:
        raise ValueError("Frozen Poisson model hash mismatch")


def feature_vector(row, rich=False):
    p2, pm = float(row["m2b_btts_probability"]), float(row["market_probability"])
    lh2, la2 = float(row["m2b_lambda_home"]), float(row["m2b_lambda_away"])
    values = [float(row["median_odds"]), float(row["bookmaker_count"]),
              float(row["outcome"] == "YES"), float(row["outcome"] == "NO"),
              lh2, la2, lh2+la2, abs(lh2-la2), p2, p2-pm]
    if rich:
        lh6, la6 = float(row["m6_lambda_home"]), float(row["m6_lambda_away"])
        p6, avg = float(row["m6_btts_probability"]), float(row["poisson_avg_probability"])
        values += [lh6, la6, lh6+la6, abs(lh6-la6), p6, p6-pm,
                   avg, avg-pm, abs(p2-p6), lh6-lh2, la6-la2]
    array = np.asarray(values, dtype=float)
    if len(array) != len(R_FEATURES if rich else U_FEATURES) or not np.all(np.isfinite(array)):
        raise ValueError("M13 feature schema/nonfinite value")
    return array


@dataclass
class OffsetBTTSModel:
    scaler: StandardScaler
    coefficients: np.ndarray
    intercept: float
    feature_names: tuple
    market_eps: float
    l2_lambda: float
    optimizer: dict

    def correction(self, rows):
        rich = self.feature_names == R_FEATURES
        if self.feature_names not in (U_FEATURES, R_FEATURES):
            raise ValueError("M13 model feature schema mismatch")
        x = np.asarray([feature_vector(row, rich) for row in rows], dtype=float)
        if not len(rows):
            return np.empty(0)
        if x.shape[1] != self.scaler.n_features_in_ or len(self.coefficients) != x.shape[1]:
            raise ValueError("M13 scaler/model width mismatch")
        return self.intercept + self.scaler.transform(x) @ self.coefficients

    def predict_proba(self, rows):
        offset = market_logit([row["market_probability"] for row in rows], self.market_eps)
        return sigmoid(offset + self.correction(rows))


def fit_offset(rows, rich=False):
    x = np.asarray([feature_vector(row, rich) for row in rows], dtype=float)
    y = np.asarray([int(row["hit"]) for row in rows], dtype=float)
    if not len(rows) or len(np.unique(y)) != 2:
        raise ValueError("Empty or single-class M13 training rows")
    scaler = StandardScaler().fit(x)
    xs = scaler.transform(x)
    offset = market_logit([row["market_probability"] for row in rows], EPS)
    def objective(parameters):
        intercept, beta = parameters[0], parameters[1:]
        z = offset + intercept + xs @ beta
        residual = sigmoid(z) - y
        value = np.sum(np.logaddexp(0, z) - y*z) + .5*L2*(beta@beta)
        gradient = np.concatenate(([np.sum(residual)], xs.T@residual + L2*beta))
        return float(value), gradient
    result = minimize(objective, np.zeros(x.shape[1]+1), jac=True, method="L-BFGS-B",
                      options={"maxiter": 5000, "ftol": 1e-12, "gtol": 1e-8})
    if not result.success:
        raise RuntimeError(f"M13 optimizer did not converge: {result.message}")
    metadata = dict(method="L-BFGS-B", maxiter=5000, ftol=1e-12, gtol=1e-8,
                    success=bool(result.success), iterations=int(result.nit), objective=float(result.fun),
                    message=str(result.message), objective_definition="sum binary NLL + 0.5*lambda*sum(beta^2); intercept unpenalized")
    return OffsetBTTSModel(scaler, np.asarray(result.x[1:], dtype=float), float(result.x[0]),
                           R_FEATURES if rich else U_FEATURES, EPS, L2, metadata)


def local_day(kickoff):
    return datetime.fromisoformat(kickoff).astimezone(ZoneInfo("Europe/Kyiv")).date().isoformat()


def top_one(rows, probability_key, *, reliability=False):
    groups = defaultdict(list)
    for row in rows:
        p, odds = float(row[probability_key]), float(row["median_odds"])
        ev = p*odds-1
        rank = (-p, -ev, 0 if row["outcome"] == "YES" else 1) if reliability else (
            -ev, -p, 0 if row["outcome"] == "YES" else 1)
        groups[int(row["match_id"])].append((rank, row))
    return sorted((min(items, key=lambda item: item[0])[1] for items in groups.values()),
                  key=lambda row: (row["kickoff"], int(row["match_id"])))


def selection_stats(rows, probability_key):
    n = len(rows)
    if not n:
        return dict(n=0, hit_rate=None, average_odds=None, mean_probability=None,
                    calibration_gap=None, mean_predicted_ev=None, profit_units=0.0, roi=None)
    hit = float(np.mean([row["hit"] for row in rows]))
    p = float(np.mean([row[probability_key] for row in rows]))
    profit = sum(float(row["median_odds"])-1 if row["hit"] else -1 for row in rows)
    return dict(n=n, hit_rate=hit, average_odds=float(np.mean([row["median_odds"] for row in rows])),
                mean_probability=p, calibration_gap=hit-p,
                mean_predicted_ev=float(np.mean([row[probability_key]*row["median_odds"]-1 for row in rows])),
                profit_units=float(profit), roi=float(profit/n))


def daily_stats(rows, all_dates, k=None):
    counts = Counter(local_day(row["kickoff"]) for row in rows)
    values = [counts[day] for day in all_dates]
    return dict(calendar_days=len(all_dates), days_at_least_1=sum(x>=1 for x in values),
                days_at_least_3=sum(x>=3 for x in values), days_at_least_5=sum(x>=5 for x in values),
                days_at_least_10=sum(x>=10 for x in values), days_full_k=sum(x>=k for x in values) if k else None,
                median_per_day=float(np.median(values)) if values else None,
                min_per_day=min(values) if values else None, max_per_day=max(values) if values else None)


def top_k_by_day(rows, probability_key, k):
    groups = defaultdict(list)
    for row in rows:
        groups[local_day(row["kickoff"])].append(row)
    chosen = []
    weakest = []
    for day in sorted(groups):
        ranked = sorted(groups[day], key=lambda row: (-row[probability_key],
                        -(row[probability_key]*row["median_odds"]-1), int(row["match_id"])))
        picks = ranked[:k]
        chosen.extend(picks)
        if picks:
            weakest.append(picks[-1][probability_key])
    return chosen, float(np.mean(weakest)) if weakest else None


def correction_stats(model, rows):
    values = np.asarray(model.correction(rows), dtype=float)
    if not len(values):
        return None
    return dict(mean=float(np.mean(values)), median=float(np.median(values)), std=float(np.std(values)),
                **{f"p{q:02d}": float(np.percentile(values,q)) for q in (5,25,75,95)})
