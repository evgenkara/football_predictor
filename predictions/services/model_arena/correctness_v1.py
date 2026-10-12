"""Alpha research: point-in-time correctness model for frozen V091 1X2 picks.

No DB writes, provider calls, tuning on holdout, or product activation.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
from collections import Counter
from datetime import timedelta
from pathlib import Path

import joblib
import numpy as np
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import brier_score_loss, log_loss
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler


VERSION = "correctness_v1"
MODEL_VERSION = "magicscore_1x2_v0.9.1"
SNAPSHOT_LABEL = "PROSPECTIVE"
EMBARGO = timedelta(hours=48)
MIN_TRAIN, MIN_VALID, MIN_HOLDOUT = 300, 50, 100
ROOT = Path("artifacts/model_lab/correctness_v1")
ODDS_BANDS = ((1.40, 1.60), (1.60, 1.80), (1.80, 2.00),
              (2.00, 2.50), (2.50, float("inf")))

FEATURE_NAMES = (
    "model_probability", "market_probability", "model_market_gap",
    "log_decimal_odds", "model_expected_return", "market_max_probability",
    "model_top_margin", "market_top_margin", "model_entropy",
    "market_entropy", "bookmakers_log1p", "hours_to_kickoff_log1p",
    "prediction_age_hours_log1p", "home_selection", "draw_selection",
    "away_selection",
)


def _probability_valid(p):
    return math.isfinite(p) and 0 <= p <= 1


def features(row):
    """Only features recorded by the pre-kickoff decision time."""
    p = float(row["p"])
    mp = float(row["market_p"])
    odds = float(row["odds"])
    probs = tuple(float(v) for v in row["model_probs"])
    market = tuple(float(v) for v in row["market_probs"])
    books = int(row["books"])
    lead = float(row["hours_to_kickoff"])
    age = float(row["prediction_age_hours"])
    outcome = row["outcome"]
    if (not all(_probability_valid(v) for v in (*probs, *market, p, mp))
            or abs(sum(probs) - 1) > 0.01
            or abs(sum(market) - 1) > 0.10
            or not math.isfinite(odds) or odds <= 1
            or books < 1 or lead <= 0 or age < 0
            or outcome not in ("H", "D", "A")):
        raise ValueError("invalid pre-match features")
    # Normalize marginal medians before computing entropy; preserve raw selected mp.
    market = tuple(v / sum(market) for v in market)

    def entropy(xs):
        return -sum(v * math.log(max(v, 1e-12)) for v in xs if v > 0)

    sm = sorted(probs, reverse=True)
    mm = sorted(market, reverse=True)
    vector = (
        p, mp, p - mp, math.log(odds), p * odds - 1,
        mm[0], sm[0] - sm[1], mm[0] - mm[1],
        entropy(probs), entropy(market), math.log1p(books),
        math.log1p(lead), math.log1p(age),
        float(outcome == "H"), float(outcome == "D"), float(outcome == "A"),
    )
    if not all(math.isfinite(x) for x in vector):
        raise ValueError("nonfinite features")
    return vector


def build_dataset():
    """Fetch only immutable pre-kickoff states with known settlements."""
    from django.db.models import F
    from predictions.models import ApiFootballOddsSnapshot, MagicscorePredictionSnapshot
    from predictions.services.official_picks import extract_match_winner_consensus
    from types import SimpleNamespace

    predictions = {
        row["match_id"]: row
        for row in MagicscorePredictionSnapshot.objects.filter(
            model_version=MODEL_VERSION,
            snapshot_label__iexact=SNAPSHOT_LABEL,
            settlement_status="SETTLED",
            correct__isnull=False,
            generated_at__lt=F("kickoff"),
            data_cutoff__lte=F("generated_at"),
            artifact_fit_cutoff__lt=F("generated_at"),
        ).values(
            "match_id", "kickoff", "generated_at", "data_cutoff",
            "artifact_fit_cutoff", "p_home", "p_draw", "p_away",
            "predicted_outcome", "correct",
        )
    }
    rows = []
    reasons = Counter()
    odds_query = ApiFootballOddsSnapshot.objects.filter(
        match_id__in=list(predictions),
        snapshot_label="T24", available=True,
    ).values("match_id", "kickoff", "captured_at", "source_updated_at", "raw_data")

    for receipt in odds_query.iterator(chunk_size=100):
        snapshot = predictions[receipt["match_id"]]
        kickoff = snapshot["kickoff"]
        captured = receipt["captured_at"]
        source_at = receipt["source_updated_at"]
        decision_at = max(captured, snapshot["generated_at"])
        if (receipt["kickoff"] != kickoff or captured >= kickoff
                or decision_at >= kickoff - timedelta(minutes=30)
                or (source_at is not None and source_at > captured)):
            reasons["noncausal_or_kickoff_mismatch"] += 1
            continue
        consensus = extract_match_winner_consensus(
            SimpleNamespace(raw_data=receipt["raw_data"])
        )
        if consensus is None:
            reasons["missing_complete_market"] += 1
            continue
        outcome = snapshot["predicted_outcome"]
        if outcome not in ("H", "D", "A"):
            reasons["invalid_outcome"] += 1
            continue
        prob_keys = ("H", "D", "A")
        model_probs = tuple(float(snapshot[x]) for x in ("p_home", "p_draw", "p_away"))
        market_probs = tuple(float(consensus["fair_probability"][x]) for x in prob_keys)
        idx = prob_keys.index(outcome)
        row = {
            "match_id": int(receipt["match_id"]),
            "kickoff": kickoff,
            "decision_at": decision_at,
            "outcome": outcome,
            "model_probs": model_probs,
            "market_probs": market_probs,
            "p": model_probs[idx],
            "market_p": market_probs[idx],
            "odds": float(consensus["odds"][outcome]),
            "books": int(consensus["bookmaker_count"]),
            "hours_to_kickoff": (kickoff - decision_at).total_seconds() / 3600,
            "prediction_age_hours": (decision_at - snapshot["generated_at"]).total_seconds() / 3600,
            "correct": int(snapshot["correct"] is True),
        }
        try:
            features(row)
        except (TypeError, ValueError, OverflowError):
            reasons["invalid_features"] += 1
            continue
        rows.append(row)
    rows.sort(key=lambda r: (r["kickoff"], r["match_id"]))
    if len({r["match_id"] for r in rows}) != len(rows):
        raise ValueError("Duplicate match: invalid sample")
    return rows, {"settled_eligible": len(predictions), "paired": len(rows),
                  "excluded": dict(sorted(reasons.items()))}


def chronological_split(rows, *, embargo=EMBARGO):
    """Time split, no fixture crosses partitions. 48h gap suppresses result overlap."""
    ordered = sorted(rows, key=lambda r: (r["kickoff"], r["match_id"]))
    n = len(ordered)
    if n < 500:
        raise ValueError("Not enough settled observations")
    dev_start = ordered[int(n * 0.65)]["kickoff"]
    holdout_start = ordered[int(n * 0.80)]["kickoff"]
    train = [r for r in ordered if r["kickoff"] < dev_start - embargo]
    dev = [r for r in ordered if dev_start <= r["kickoff"] < holdout_start - embargo]
    holdout = [r for r in ordered if r["kickoff"] >= holdout_start]
    if (len(train) < MIN_TRAIN or len(dev) < MIN_VALID
            or len(holdout) < MIN_HOLDOUT):
        raise ValueError(f"Insufficient after embargo: train={len(train)} "
                         f"dev={len(dev)} holdout={len(holdout)}")
    assert max(r["kickoff"] for r in train) + embargo < min(r["kickoff"] for r in dev)
    assert max(r["kickoff"] for r in dev) + embargo < min(r["kickoff"] for r in holdout)
    return train, dev, holdout


def make_estimator():
    return Pipeline([
        ("impute", SimpleImputer(strategy="median")),
        ("scale", StandardScaler()),
        ("classifier", LogisticRegression(C=1.0, max_iter=1000,
                                           random_state=20261011)),
    ])


def _array(rows):
    return np.asarray([features(r) for r in rows], dtype=np.float64)


def _metrics(rows, probabilities):
    y = np.array([r["correct"] for r in rows], dtype=int)
    prob = np.clip(np.asarray(probabilities, dtype=float), 1e-7, 1 - 1e-7)
    return {
        "n": len(rows),
        "brier": float(brier_score_loss(y, prob)),
        "log_loss": float(log_loss(y, prob, labels=[0, 1])),
        "mean_estimate": float(np.mean(prob)),
        "actual_hit_rate": float(np.mean(y)),
    }


def _selection_metrics(selected):
    n = len(selected)
    if not n:
        return {"n": 0, "hit_rate": None, "roi": None, "mean_odds": None}
    wins = sum(r["correct"] for r in selected)
    profit = sum((r["odds"] - 1) if r["correct"] else -1 for r in selected)
    return {"n": n, "hits": wins, "hit_rate": wins / n,
            "roi": profit / n, "mean_odds": sum(r["odds"] for r in selected) / n}


def compare_fixed_volume(rows, probabilities, *, fraction=0.20):
    """Descriptive offline rank at fixed 20% within each odds band.

    Not a deployable historical replay: cross-date ranks use full evaluation cohort.
    Neither observed results nor ROI enter the rank decision.
    """
    if len(rows) != len(probabilities):
        raise ValueError("mismatched length")
    positions = []
    for low, high in ODDS_BANDS:
        group = [i for i, r in enumerate(rows) if low <= r["odds"] < high]
        k = int(len(group) * fraction)
        if k:
            positions.append((group, k))

    def select(score):
        index = [i for group, k in positions for i in sorted(
            group, key=lambda j: (-float(score[j]), rows[j]["match_id"])
        )[:k]]
        return _selection_metrics([rows[i] for i in index])

    result = {
        "model": select(probabilities),
        "v091_probability": select([r["p"] for r in rows]),
        "market_fair_probability": select([r["market_p"] for r in rows]),
    }
    count = result["model"]["n"]
    assert all(x["n"] == count for x in result.values())
    return result


def _atomic_json(path, value):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
    os.replace(tmp, path)


def run(*, output_dir=ROOT):
    rows, coverage = build_dataset()
    train, dev, test = chronological_split(rows)
    estimator = make_estimator()
    estimator.fit(_array(train), np.array([r["correct"] for r in train]))

    def assess(cohort):
        pred = estimator.predict_proba(_array(cohort))[:, 1]
        return {
            "correctness_model": _metrics(cohort, pred),
            "v091_probability": _metrics(cohort, [r["p"] for r in cohort]),
            "market_fair_probability": _metrics(cohort, [r["market_p"] for r in cohort]),
            "legacy_current_p60_odds140": _selection_metrics(
                [r for r in cohort if r["p"] >= 0.60 and r["odds"] >= 1.40]
            ),
            "fixed_volume_top20pct_by_odds_band": compare_fixed_volume(cohort, pred),
        }

    validation = assess(dev)
    holdout = assess(test)
    result = {
        "version": VERSION,
        "status": "RESEARCH_ONLY_NO_PRODUCT_PROMOTION",
        "training_policy": "fixed_L2_logistic_C_1_no_grid_search",
        "temporal_policy": "chronological_kickoff_split_65_15_20_with_48h_embargo",
        "ranking_note": "offline full-cohort rankings NOT deployable real-time replay",
        "feature_names": list(FEATURE_NAMES),
        "coverage": coverage,
        "counts": {"train": len(train), "validation": len(dev), "holdout": len(test)},
        "boundaries": {
            "train_last_kickoff": train[-1]["kickoff"].isoformat(),
            "validation_first_kickoff": dev[0]["kickoff"].isoformat(),
            "validation_last_kickoff": dev[-1]["kickoff"].isoformat(),
            "holdout_first_kickoff": test[0]["kickoff"].isoformat(),
            "holdout_last_kickoff": test[-1]["kickoff"].isoformat(),
        },
        "validation": validation,
        "holdout": holdout,
    }
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    tmp = output_dir / "model.joblib.tmp"
    joblib.dump(estimator, tmp)
    os.replace(tmp, output_dir / "model.joblib")
    result["model_sha256"] = hashlib.sha256((output_dir / "model.joblib").read_bytes()).hexdigest()
    _atomic_json(output_dir / "report.json", result)
    return result
