"""Deterministic primitives for the V091 modernization laboratory.

This module deliberately has no imports from publication, Telegram, or product
selection code.  Database extraction lives in the management command; every
fit/evaluation function here consumes an immutable list of dictionaries.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import math
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import balanced_accuracy_score


LABELS = ("H", "D", "A")
PROBABILITY_FIELDS = ("p_home", "p_draw", "p_away")
FORBIDDEN_TOKENS = (
    "actual", "final_score", "home_score", "away_score", "result",
    "settled", "correct", "post_match", "future", "roi", "hit",
)


def canonical_json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def sha256_bytes(payload):
    return hashlib.sha256(payload).hexdigest()


def sha256_file(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + "\n")


def write_jsonl_gz(path, rows):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as output:
        # An empty embedded filename plus mtime=0 makes bytes independent of the
        # destination path and wall clock.
        with gzip.GzipFile(filename="", fileobj=output, mode="wb", mtime=0) as raw:
            with __import__("io").TextIOWrapper(raw, encoding="utf-8", newline="\n") as stream:
                for row in rows:
                    stream.write(canonical_json(row) + "\n")


def read_jsonl_gz(path):
    with gzip.open(path, "rt", encoding="utf-8") as stream:
        return [json.loads(line) for line in stream if line.strip()]


def validate_probability_vector(values, tolerance=1e-8):
    values = tuple(float(value) for value in values)
    if len(values) != 3 or not all(math.isfinite(value) for value in values):
        raise ValueError("probabilities must be three finite values in H/D/A order")
    if not all(0.0 <= value <= 1.0 for value in values):
        raise ValueError("probability outside [0,1]")
    if abs(sum(values) - 1.0) > tolerance:
        raise ValueError("probabilities do not sum to one")
    return values


def validate_rows(rows):
    seen = set()
    previous = None
    for row in rows:
        identity = str(row["fixture_id"])
        if identity in seen:
            raise ValueError(f"duplicate fixture_id: {identity}")
        seen.add(identity)
        kickoff = datetime.fromisoformat(row["kickoff"])
        if previous is not None and kickoff < previous:
            raise ValueError("rows are not chronologically ordered")
        previous = kickoff
        if row["actual_class"] not in LABELS:
            raise ValueError("invalid H/D/A target")
        probs = validate_probability_vector(row[name] for name in PROBABILITY_FIELDS)
        if row["predicted_class"] != LABELS[int(np.argmax(probs))]:
            raise ValueError("predicted class does not match probability argmax")
        if abs(float(row["confidence"]) - max(probs)) > 1e-8:
            raise ValueError("confidence does not match maximum probability")
        for field in ("generated_at", "data_cutoff"):
            if datetime.fromisoformat(row[field]) >= kickoff:
                raise ValueError(f"{field} is not pre-match")
        market = row.get("market")
        if market:
            if datetime.fromisoformat(market["captured_at"]) >= kickoff:
                raise ValueError("future odds snapshot")
            validate_probability_vector(market[name] for name in PROBABILITY_FIELDS)
    return True


def audit_features(feature_names):
    audit = []
    passed = True
    for name in feature_names:
        lowered = name.lower()
        classification = "SAFE_PREMATCH"
        reason = "immutable pre-match model or context value"
        if name in {"fixture_id", "kickoff", "competition_id"}:
            classification, reason = "SAFE_STATIC", "identity or schedule metadata"
        elif name.startswith("market_"):
            classification, reason = "SAFE_MARKET", "canonical fixed-cutoff market value"
        elif any(token in lowered for token in FORBIDDEN_TOKENS):
            classification, reason = "FORBIDDEN", "outcome/post-match token"
            passed = False
        audit.append({"feature": name, "classification": classification, "reason": reason})
    return {"passed": passed, "fail_closed": True, "features": audit}


def temporal_protocol(rows):
    """Freeze date-group splits: oldest 60%, next 20%, latest 20% sealed."""
    dates = sorted({row["kickoff"][:10] for row in rows})
    if len(dates) < 5:
        raise ValueError("at least five kickoff dates are required")
    train_end = max(1, int(len(dates) * 0.60))
    validation_end = max(train_end + 1, int(len(dates) * 0.80))
    validation_end = min(validation_end, len(dates) - 1)
    assignment = {}
    for date in dates[:train_end]:
        assignment[date] = "development_train"
    for date in dates[train_end:validation_end]:
        assignment[date] = "development_validation"
    for date in dates[validation_end:]:
        assignment[date] = "locked_holdout"
    counts = Counter(assignment[row["kickoff"][:10]] for row in rows)
    return {
        "method": "chronological kickoff-date groups; 60/20/20 approximate",
        "date_count": len(dates),
        "development_train": {"dates": dates[:train_end], "n": counts["development_train"]},
        "development_validation": {"dates": dates[train_end:validation_end], "n": counts["development_validation"]},
        "locked_holdout": {"dates": dates[validation_end:], "n": counts["locked_holdout"], "opened": False},
    }


def select_split(rows, protocol, split):
    dates = set(protocol[split]["dates"])
    return [row for row in rows if row["kickoff"][:10] in dates]


def probabilities(row, prefix=""):
    return np.asarray([row[f"{prefix}{name}"] for name in PROBABILITY_FIELDS], dtype=float)


def rps(probability, outcome):
    truth = np.zeros(3); truth[LABELS.index(outcome)] = 1.0
    return float(np.sum((np.cumsum(probability)[:-1] - np.cumsum(truth)[:-1]) ** 2) / 2.0)


def expected_calibration_error(probability, targets, bins=10):
    confidence = probability.max(axis=1)
    correct = probability.argmax(axis=1) == targets
    total = len(targets); value = 0.0
    details = []
    for low in np.linspace(0, 1, bins, endpoint=False):
        high = low + 1 / bins
        mask = (confidence >= low) & ((confidence < high) if high < 1 else (confidence <= high))
        n = int(mask.sum())
        if not n:
            continue
        accuracy = float(correct[mask].mean()); mean_conf = float(confidence[mask].mean())
        value += n / total * abs(accuracy - mean_conf)
        details.append({"low": float(low), "high": float(high), "n": n, "accuracy": accuracy, "mean_confidence": mean_conf})
    return float(value), details


def draw_reliability(probability, targets, bins=10):
    values = probability[:, 1]
    actual = targets == 1
    details = []
    for low in np.linspace(0, 1, bins, endpoint=False):
        high = low + 1 / bins
        mask = (values >= low) & ((values < high) if high < 1 else (values <= high))
        if mask.any():
            details.append({"low": float(low), "high": float(high), "n": int(mask.sum()),
                            "mean_p_draw": float(values[mask].mean()), "actual_draw_rate": float(actual[mask].mean())})
    return details


def metrics(rows, probability_matrix=None):
    if not rows:
        return None
    p = probability_matrix if probability_matrix is not None else np.asarray([probabilities(row) for row in rows])
    p = np.asarray([validate_probability_vector(v) for v in p])
    y = np.asarray([LABELS.index(row["actual_class"]) for row in rows])
    pred = p.argmax(axis=1); onehot = np.eye(3)[y]
    cm = [[int(np.sum((y == i) & (pred == j))) for j in range(3)] for i in range(3)]
    draw_tp = cm[1][1]; draw_actual = sum(cm[1]); draw_pred = sum(row[1] for row in cm)
    ece, reliability = expected_calibration_error(p, y)
    recalls = {LABELS[i]: (cm[i][i] / sum(cm[i]) if sum(cm[i]) else None) for i in range(3)}
    return {
        "n": len(rows),
        "log_loss": float(np.mean(-np.log(np.clip(p[np.arange(len(y)), y], 1e-15, 1)))),
        "brier": float(np.mean(np.sum((p - onehot) ** 2, axis=1))),
        "rps": float(np.mean([rps(v, rows[i]["actual_class"]) for i, v in enumerate(p)])),
        "accuracy": float(np.mean(pred == y)),
        "balanced_accuracy": float(balanced_accuracy_score(y, pred)),
        "class_recall": recalls,
        "draw_recall": draw_tp / draw_actual if draw_actual else None,
        "draw_precision": draw_tp / draw_pred if draw_pred else None,
        "predicted_draw_frequency": float(np.mean(pred == 1)),
        "mean_p_draw": float(np.mean(p[:, 1])),
        "median_p_draw": float(np.median(p[:, 1])),
        "max_p_draw": float(np.max(p[:, 1])),
        "draw_brier_contribution": float(np.mean((p[:, 1] - (y == 1)) ** 2)),
        "draw_binary_log_loss": float(np.mean(-(y == 1).astype(float)*np.log(np.clip(p[:, 1],1e-15,1))
                                                  -(y != 1).astype(float)*np.log(np.clip(1-p[:, 1],1e-15,1)))),
        "p_draw_reliability_bins": draw_reliability(p, y),
        "ece_10": ece,
        "confusion_matrix_HDA": cm,
        "reliability_bins": reliability,
    }


class TwoStageDrawModel:
    """Draw probability plus conditional H/A, reconstructed without mass loss."""
    def __init__(self):
        self.draw = LogisticRegression(C=1.0, max_iter=1000, random_state=20260930)
        self.side = LogisticRegression(C=1.0, max_iter=1000, random_state=20260930)

    @staticmethod
    def _x(rows):
        p = np.asarray([probabilities(row) for row in rows])
        return np.column_stack((np.log(np.clip(p[:, 1], 1e-9, 1) / np.clip(1-p[:, 1], 1e-9, 1)),
                                np.log(np.clip(p[:, 0], 1e-9, 1) / np.clip(p[:, 2], 1e-9, 1))))

    def fit(self, rows):
        x = self._x(rows); y = np.asarray([LABELS.index(r["actual_class"]) for r in rows])
        self.draw.fit(x, y == 1)
        mask = y != 1
        self.side.fit(x[mask], y[mask] == 0)
        return self

    def predict_proba(self, rows):
        x = self._x(rows)
        pd = self.draw.predict_proba(x)[:, list(self.draw.classes_).index(True)]
        ph_non_draw = self.side.predict_proba(x)[:, list(self.side.classes_).index(True)]
        return np.column_stack(((1-pd)*ph_non_draw, pd, (1-pd)*(1-ph_non_draw)))


class MarketResidualModel:
    def __init__(self):
        self.model = LogisticRegression(C=1.0, max_iter=1000, random_state=20260930)

    @staticmethod
    def _x(rows):
        model = np.asarray([probabilities(row) for row in rows])
        market = np.asarray([[row["market"][name] for name in PROBABILITY_FIELDS] for row in rows])
        return np.column_stack((np.log(np.clip(model[:, :2], 1e-9, 1) / np.clip(model[:, 2:3], 1e-9, 1)),
                                np.log(np.clip(market[:, :2], 1e-9, 1) / np.clip(market[:, 2:3], 1e-9, 1)),
                                [row["market"]["entropy"] for row in rows],
                                [row["market"]["overround"] for row in rows]))

    def fit(self, rows):
        self.model.fit(self._x(rows), [LABELS.index(r["actual_class"]) for r in rows]); return self

    def predict_proba(self, rows):
        raw = self.model.predict_proba(self._x(rows)); result = np.zeros((len(rows), 3))
        for index, label in enumerate(self.model.classes_): result[:, int(label)] = raw[:, index]
        return result


def paired_bootstrap(rows, candidate_p, baseline_p, iterations=1000, seed=20260930):
    rng = np.random.default_rng(seed); n = len(rows)
    y = np.asarray([LABELS.index(r["actual_class"]) for r in rows])
    def losses(p):
        return -np.log(np.clip(p[np.arange(n), y], 1e-15, 1)), np.sum((p-np.eye(3)[y])**2, axis=1)
    c_ll,c_br=losses(candidate_p); b_ll,b_br=losses(baseline_p)
    result={}
    for name, delta in (("log_loss",c_ll-b_ll),("brier",c_br-b_br)):
        samples=np.asarray([delta[rng.integers(0,n,n)].mean() for _ in range(iterations)])
        result[name]={"delta":float(delta.mean()),"ci95":[float(np.quantile(samples,.025)),float(np.quantile(samples,.975))]}
    return result
