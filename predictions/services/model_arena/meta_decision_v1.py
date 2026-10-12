"""Causal, coherent market/source mixture on the frozen M17 historical dataset.

Research only: the M17 historical bookmaker consensus is CLOSING odds with no
verified capture timestamp. Never serve these weights on T24 or in production.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from math import log1p

import numpy as np
from scipy.optimize import minimize
from scipy.special import expit

VERSION = "meta_decision_v1"
FAMILIES = {"1X2": ("H", "D", "A"), "OU25": ("OVER", "UNDER")}
FEATURES = (
    "market_top_probability", "market_margin", "source_top_probability",
    "source_margin", "total_variation", "top_agreement",
    "source_at_market_top_minus_market", "log_bookmaker_count",
)
L2 = 0.25
EPS = 1e-12


def build_groups(rows):
    """Accept only complete, consistent pre-match probability vectors."""
    indexed = defaultdict(dict)
    meta = {}
    for row in rows:
        family = row["market_family"]
        if family not in FAMILIES:
            raise ValueError(f"Unsupported market family: {family}")
        outcome = row["outcome"]
        if outcome not in FAMILIES[family]:
            raise ValueError(f"Unknown outcome {outcome} in {family}")
        key = (int(row["match_id"]), row["kickoff"], family)
        if outcome in indexed[key]:
            raise ValueError(f"Duplicate outcome in group {key}: {outcome}")
        indexed[key][outcome] = row
        if key not in meta:
            meta[key] = (row["split"], row["source_model_identity"])
        elif meta[key] != (row["split"], row["source_model_identity"]):
            raise ValueError(f"Mixed splits or experts in {key}")

    groups = []
    for key, by_outcome in sorted(indexed.items(), key=lambda item: (item[0][1], item[0][0], item[0][2])):
        outcomes = FAMILIES[key[2]]
        if set(by_outcome) != set(outcomes):
            raise ValueError(f"Incomplete outcomes: {key}")
        ordered = [by_outcome[outcome] for outcome in outcomes]
        market = np.array([r["market_probability"] for r in ordered], dtype=float)
        source = np.array([r["source_model_probability"] for r in ordered], dtype=float)
        hits = [r["hit"] for r in ordered]
        counts = {int(r["bookmaker_count"]) for r in ordered}
        if len(counts) != 1 or min(counts) <= 0:
            raise ValueError(f"Inconsistent bookmaker_count: {key}")
        if (not np.all(np.isfinite(market)) or not np.all(np.isfinite(source))
                or np.any(market <= 0) or np.any(source <= 0)
                or abs(float(market.sum()) - 1) > 1e-5
                or abs(float(source.sum()) - 1) > 1e-5):
            raise ValueError(f"Invalid probability simplex: {key}")
        if any(type(h) not in (bool, int) or h not in (0, 1) for h in hits) or sum(hits) != 1:
            raise ValueError(f"Invalid actual outcome labels: {key}")
        market /= market.sum()
        source /= source.sum()
        market_order = np.sort(market)[::-1]
        source_order = np.sort(source)[::-1]
        market_top = int(np.argmax(market))
        source_top = int(np.argmax(source))
        features = np.array([
            market_order[0], market_order[0] - market_order[1],
            source_order[0], source_order[0] - source_order[1],
            0.5 * float(np.abs(source - market).sum()),
            int(market_top == source_top),
            source[market_top] - market[market_top],
            log1p(next(iter(counts))),
        ], dtype=float)
        groups.append({
            "match_id": key[0], "kickoff": key[1], "family": key[2],
            "split": meta[key][0], "expert": meta[key][1],
            "market": market, "source": source, "actual": hits.index(1),
            "features": features,
        })
    return groups


@dataclass
class Gate:
    family: str
    center: np.ndarray
    scale: np.ndarray
    weights: np.ndarray
    train_groups: int

    def mixing_weights(self, groups):
        if any(g["family"] != self.family for g in groups):
            raise ValueError("Gate family mismatch")
        if not groups:
            return np.empty(0, dtype=float)
        features = np.vstack([g["features"] for g in groups])
        normalized = (features - self.center) / self.scale
        design = np.column_stack((np.ones(len(groups)), normalized))
        return expit(design @ self.weights)

    def predict(self, groups):
        weights = self.mixing_weights(groups)
        return [((1.0 - w) * g["market"] + w * g["source"]) for g, w in zip(groups, weights)]

    def metadata(self):
        return {"family": self.family, "features": list(FEATURES),
                "center": self.center.tolist(), "scale": self.scale.tolist(),
                "weights": self.weights.tolist(), "train_groups": self.train_groups,
                "l2": L2}


def fit_gate(groups, family):
    """Fit by complete-match proper log loss, never by selecting lucky picks."""
    train = [g for g in groups if g["family"] == family and g["split"] == "TRAIN"]
    if len(train) < 20:
        raise ValueError(f"Not enough TRAIN groups for {family}")
    matrix = np.vstack([g["features"] for g in train])
    center = matrix.mean(axis=0)
    scale = matrix.std(axis=0)
    scale[scale < 1e-9] = 1.0
    design = np.column_stack((np.ones(len(train)), (matrix - center) / scale))
    market_actual = np.array([g["market"][g["actual"]] for g in train])
    source_actual = np.array([g["source"][g["actual"]] for g in train])

    def objective(theta):
        weight = expit(design @ theta)
        chosen = np.maximum(market_actual + weight * (source_actual - market_actual), EPS)
        loss = -np.log(chosen).mean() + 0.5 * L2 * float(theta[1:] @ theta[1:])
        derivative = -(source_actual - market_actual) / chosen * weight * (1 - weight)
        gradient = (design.T @ derivative) / len(train)
        gradient[1:] += L2 * theta[1:]
        return float(loss), gradient

    initial = np.zeros(design.shape[1], dtype=float)
    initial[0] = -2.0
    result = minimize(objective, initial, jac=True, method="L-BFGS-B",
                      options={"maxiter": 1000, "ftol": 1e-12})
    if not result.success or not np.all(np.isfinite(result.x)):
        raise RuntimeError(f"{family} gate optimizer failed: {result.message}")
    return Gate(family, center, scale, result.x, len(train))


def _quality(groups, probabilities):
    if not groups:
        return {"matches": 0, "log_loss": None, "brier": None, "accuracy": None}
    actual = np.array([g["actual"] for g in groups], dtype=int)
    matrix = np.vstack(probabilities)
    if not np.all(np.isfinite(matrix)) or not np.allclose(matrix.sum(axis=1), 1.0, atol=1e-10):
        raise ValueError("Incoherent probability vector")
    one_hot = np.zeros_like(matrix)
    one_hot[np.arange(len(groups)), actual] = 1
    return {"matches": len(groups),
            "log_loss": float(-np.log(np.maximum(matrix[np.arange(len(groups)), actual], EPS)).mean()),
            "brier": float(np.square(matrix - one_hot).sum(axis=1).mean()),
            "accuracy": float((np.argmax(matrix, axis=1) == actual).mean())}


def _error_regimes(groups, predictions):
    """Descriptive error associations, never claims of causal explanations."""
    by_regime = defaultdict(list)
    for index, group in enumerate(groups):
        features = group["features"]
        regime = ("DISAGREE" if features[5] < 0.5
                  else "AGREE_LARGE_GAP" if features[4] >= 0.05
                  else "AGREE_SMALL_GAP")
        by_regime[regime].append(index)
    result = {}
    for regime, indices in sorted(by_regime.items()):
        subset = [groups[index] for index in indices]
        chosen = [predictions[index] for index in indices]
        market = _quality(subset, [group["market"] for group in subset])
        source = _quality(subset, [group["source"] for group in subset])
        gated = _quality(subset, chosen)
        result[regime] = {
            "matches": len(subset),
            "market_wrong_rate": 1 - market["accuracy"],
            "source_wrong_rate": 1 - source["accuracy"],
            "gated_wrong_rate": 1 - gated["accuracy"],
            "gated_minus_market_log_loss": gated["log_loss"] - market["log_loss"],
        }
    return result


def benchmark(groups, gates):
    """VALIDATION selects gate or market; ARCHIVE_HOLDOUT is exposed evidence only."""
    report = {"version": VERSION, "models": {k: g.metadata() for k, g in gates.items()},
              "selection_policy": {}, "evaluation": {}, "error_regimes": {},
              "historical_odds_warning": "Closing odds lack causal capture time; not T24-ready",
              "archive_warning": "ARCHIVE_HOLDOUT was previously exposed; not a fresh confirmation"}
    for family, gate in sorted(gates.items()):
        valid = [g for g in groups if g["family"] == family and g["split"] == "VALIDATION"]
        if not valid:
            raise ValueError(f"Missing VALIDATION groups for {family}")
        market_quality = _quality(valid, [g["market"] for g in valid])
        gate_quality = _quality(valid, gate.predict(valid))
        report["selection_policy"][family] = (
            "GATED" if gate_quality["log_loss"] < market_quality["log_loss"]
            and gate_quality["brier"] < market_quality["brier"] else "MARKET"
        )
        report["evaluation"][family] = {}
        for split in ("TRAIN", "VALIDATION", "ARCHIVE_HOLDOUT"):
            cohort = [g for g in groups if g["family"] == family and g["split"] == split]
            prediction = gate.predict(cohort)
            policy = report["selection_policy"][family]
            if split != "TRAIN":
                report["error_regimes"].setdefault(family, {})[split] = _error_regimes(cohort, prediction)
            report["evaluation"][family][split] = {
                "market": _quality(cohort, [g["market"] for g in cohort]),
                "source": _quality(cohort, [g["source"] for g in cohort]),
                "gated": _quality(cohort, prediction),
                "selected": _quality(cohort, prediction if policy == "GATED" else [g["market"] for g in cohort]),
                "mean_source_weight": float(gate.mixing_weights(cohort).mean()) if cohort else None,
            }
    return report


def run_experiment(rows):
    groups = build_groups(rows)
    gates = {family: fit_gate(groups, family) for family in FAMILIES}
    return benchmark(groups, gates)
