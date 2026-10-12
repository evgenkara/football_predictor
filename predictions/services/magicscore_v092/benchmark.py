"""Paired, prospective-only chronological evaluation. No fitting occurs here."""

import json
from collections import defaultdict
from datetime import datetime
from pathlib import Path

import numpy as np
from sklearn.metrics import average_precision_score, roc_auc_score
from django.db.models.functions import Greatest

from football.models import MatchStatistics
from predictions.models import MagicscorePredictionSnapshot
from predictions.services.magicscore_v091.constants import MODEL_VERSION as BASELINE_VERSION
from predictions.services.magicscore_v091.predictor import MagicscoreV091Predictor

from .attack_defense import AttackDefenseState
from .features import FeatureState, finished_statistics
from .predictor import MagicscoreV092BatchContext, MagicscoreV092Predictor


LABELS = ("H", "D", "A")
CONFIDENCE_BANDS = ((0.5, 0.6), (0.6, 0.65), (0.65, 0.7),
                    (0.7, 0.75), (0.75, 0.8), (0.8, float("inf")))
RECENCY_BANDS = ((0, 7), (7, 14), (14, 30), (30, 60),
                 (60, 90), (90, 180), (180, float("inf")))


def _group(rows):
    if not rows:
        return {"n": 0}
    truth = np.asarray([LABELS.index(row["actual"]) for row in rows])
    probabilities = np.asarray([row["probabilities"] for row in rows], dtype=float)
    guesses = probabilities.argmax(axis=1)
    confidence = probabilities.max(axis=1)
    draw = (truth == 1).astype(int)
    non_draw = truth != 1
    result = {
        "n": len(rows),
        "accuracy": float(np.mean(guesses == truth)),
        "multiclass_logloss": float(-np.mean(np.log(np.clip(probabilities[np.arange(len(rows)), truth], 1e-9, 1)))),
        "multiclass_brier": float(np.mean(np.sum((probabilities - np.eye(3)[truth]) ** 2, axis=1))),
        "mean_confidence": float(np.mean(confidence)),
        "calibration_gap": float(np.mean(guesses == truth) - np.mean(confidence)),
        "actual_draw_rate": float(np.mean(draw)),
        "predicted_draw_count": int(np.sum(guesses == 1)),
        "draw_auc": float(roc_auc_score(draw, probabilities[:, 1])) if len(set(draw)) == 2 else None,
        "draw_average_precision": float(average_precision_score(draw, probabilities[:, 1])) if np.any(draw) else None,
        "p_draw_actual_draw": float(np.mean(probabilities[draw == 1, 1])) if np.any(draw) else None,
        "p_draw_actual_non_draw": float(np.mean(probabilities[draw == 0, 1])) if np.any(draw == 0) else None,
    }
    if np.any(non_draw):
        actual_home = (truth[non_draw] == 0).astype(int)
        ha_p = probabilities[non_draw, 0] / (probabilities[non_draw, 0] + probabilities[non_draw, 2])
        result["ha"] = {
            "n": int(np.sum(non_draw)),
            "accuracy": float(np.mean((ha_p >= 0.5) == actual_home)),
            "auc": float(roc_auc_score(actual_home, ha_p)) if len(set(actual_home)) == 2 else None,
            "logloss": float(-np.mean(actual_home * np.log(np.clip(ha_p, 1e-9, 1)) + (1 - actual_home) * np.log(np.clip(1 - ha_p, 1e-9, 1)))),
            "brier": float(np.mean((ha_p - actual_home) ** 2)),
        }
    return result


def _bucket(rows, key, bands):
    result = {}
    for low, high in bands:
        label = f"{low:g}-{high:g}" if np.isfinite(high) else f">={low:g}"
        result[label] = _group([row for row in rows if low <= row[key] < high])
    return result


def summarize(rows):
    result = _group(rows)
    if not rows:
        return result
    for row in rows:
        row["confidence"] = max(row["probabilities"])
    result["confidence_bands"] = _bucket(rows, "confidence", CONFIDENCE_BANDS)
    result["recency_bands"] = _bucket(rows, "recency", RECENCY_BANDS)
    result["recency_broad"] = {
        "<=30d": _group([row for row in rows if row["recency"] <= 30]),
        "30-90d": _group([row for row in rows if 30 < row["recency"] <= 90]),
        ">90d": _group([row for row in rows if row["recency"] > 90]),
    }
    result["raw_coverage_bands"] = {
        "0%": _group([row for row in rows if row["coverage"] == 0]),
        "0-25%": _group([row for row in rows if 0 < row["coverage"] < 0.25]),
        "25-75%": _group([row for row in rows if 0.25 <= row["coverage"] < 0.75]),
        ">=75%": _group([row for row in rows if row["coverage"] >= 0.75]),
    }
    return result


def _research_rows(snapshot, prediction, features):
    coverage = np.mean((features["home_raw_value_coverage"], features["away_raw_value_coverage"]))
    recency = features["max_days_since_last_match"]
    common = {"actual": snapshot.actual_outcome, "coverage": float(coverage), "recency": float(recency)}
    return ({**common, "probabilities": (snapshot.p_home, snapshot.p_draw, snapshot.p_away)},
            {**common, "probabilities": (prediction["p_home"], prediction["p_draw"], prediction["p_away"])})


def _gain_outside_tiny_bands(baseline_rows, candidate_rows):
    """Require holdout logloss gain after excluding candidate bands with <50 rows."""
    band_ids = []
    for row in candidate_rows:
        confidence = max(row["probabilities"])
        band_ids.append(next((index for index, (low, high) in enumerate(CONFIDENCE_BANDS)
                              if low <= confidence < high), -1))
    counts = {index: band_ids.count(index) for index in set(band_ids)}
    gains = []
    for baseline, candidate, band_id in zip(baseline_rows, candidate_rows, band_ids):
        if counts[band_id] < 50:
            continue
        actual = LABELS.index(candidate["actual"])
        gains.append(np.log(max(candidate["probabilities"][actual], 1e-9)) -
                     np.log(max(baseline["probabilities"][actual], 1e-9)))
    return bool(gains and np.mean(gains) > 0)


def run_benchmark(artifact_dir, baseline_dir, development_end, output_json, progress=None,
                  *, form_half_life=60.0, elo_half_life=180.0, ad_half_life=180.0):
    output_path = Path(output_json)
    if output_path.exists():
        raise FileExistsError(f"Refusing to overwrite benchmark: {output_path}")
    predictor = MagicscoreV092Predictor(artifact_dir, form_half_life=form_half_life,
        elo_half_life=elo_half_life, ad_half_life=ad_half_life)
    baseline_manifest = MagicscoreV091Predictor(baseline_dir).manifest
    if baseline_manifest["model_version"] != BASELINE_VERSION:
        raise ValueError("Baseline artifact is not v0.9.1")
    if predictor.manifest["fit_cutoff"] != baseline_manifest["fit_cutoff"]:
        raise ValueError("Research and baseline fit cutoffs differ")
    cutoff = datetime.fromisoformat(predictor.manifest["fit_cutoff"])
    snapshots = list(MagicscorePredictionSnapshot.objects.filter(
        model_version=BASELINE_VERSION, snapshot_label="PROSPECTIVE", settled=True,
        settlement_status="SETTLED", data_cutoff__gt=cutoff,
        artifact_fit_cutoff=cutoff, actual_outcome__in=LABELS,
    ).select_related("match").order_by("data_cutoff", "pk"))
    if not snapshots:
        raise ValueError("No settled comparable prospective v0.9.1 snapshots after fit cutoff")
    if development_end.tzinfo is None or not snapshots[0].kickoff < development_end < max(s.kickoff for s in snapshots):
        raise ValueError("Development boundary must be timezone-aware and separate both periods")
    constants = predictor.manifest["frozen_constants"]
    features = FeatureState(constants["form_half_life_days"], constants["elo_half_life_days"])
    ad = AttackDefenseState(constants["ad_half_life_days"])
    seen = set()
    last_seen_kickoff = {}
    late_team_rows = 0

    def apply(statistics):
        nonlocal late_team_rows
        if statistics.match_id in seen:
            return
        match = statistics.match
        if any(match.start_timestamp < last_seen_kickoff.get(team_id, match.start_timestamp)
               for team_id in (match.home_team_id, match.away_team_id)):
            late_team_rows += 1
            return
        seen.add(statistics.match_id)
        features.update(statistics)
        ad.update(match.home_team_id, match.away_team_id, match.tournament_id,
                  int(match.home_score), int(match.away_score), match.start_timestamp)
        last_seen_kickoff[match.home_team_id] = match.start_timestamp
        last_seen_kickoff[match.away_team_id] = match.start_timestamp

    first, last = snapshots[0].data_cutoff, snapshots[-1].data_cutoff
    for index, stat in enumerate(finished_statistics(before=first, available_before=first).iterator(chunk_size=3000)):
        apply(stat)
        if progress and index and index % 100000 == 0:
            progress(f"history rows {index:,}")
    # Newly available statistics are applied only after their recorded creation time.
    new_rows = iter(MatchStatistics.objects.filter(
        provider="api_football", match__status="finished", created_at__gte=first,
        created_at__lt=last, match__start_timestamp__lt=last,
        match__home_score__isnull=False, match__away_score__isnull=False,
    ).annotate(available_at=Greatest("created_at", "match__start_timestamp")
    ).select_related("match").order_by("available_at", "match_id", "id").iterator(chunk_size=3000))
    upcoming = next(new_rows, None)
    paired = {"development": {"v091": [], "v092": []}, "holdout": {"v091": [], "v092": []}}
    omitted = defaultdict(int)
    for index, snapshot in enumerate(snapshots, 1):
        as_of = snapshot.data_cutoff
        while upcoming is not None and upcoming.available_at < as_of:
            if upcoming.match.start_timestamp < as_of:
                apply(upcoming)
            upcoming = next(new_rows, None)
        match = snapshot.match
        if as_of >= match.start_timestamp:
            omitted["invalid_cutoff"] += 1
            continue
        if not features.ready(match.home_team_id, match.away_team_id):
            omitted["insufficient_history"] += 1
            continue
        context = MagicscoreV092BatchContext(
            predictor=predictor, as_of=as_of, feature_state=features, attack_defense_state=ad)
        prediction = context.predict(match)
        inputs = features.build(match.home_team_id, match.away_team_id, as_of)
        baseline_row, research_row = _research_rows(snapshot, prediction, inputs)
        period = "development" if snapshot.kickoff < development_end else "holdout"
        paired[period]["v091"].append(baseline_row)
        paired[period]["v092"].append(research_row)
        if progress and index % 250 == 0:
            progress(f"scored {index:,}/{len(snapshots):,} snapshots")
    output = {
        "candidate_id": "V092-B" if (constants["form_half_life_days"], constants["elo_half_life_days"],
                                      constants["ad_half_life_days"]) == (60.0, 180.0, 180.0) else "custom",
        "method": "Paired settled prospective snapshots; v0.9.2 state replayed at each recorded data_cutoff. Fixed 60/180/180 day half-lives; no holdout tuning.",
        "fit_cutoff": cutoff.isoformat(), "development_end": development_end.isoformat(),
        "candidate_parameters": {key: constants[key] for key in ("form_half_life_days", "elo_half_life_days", "ad_half_life_days")},
        "snapshots_available": len(snapshots), "omitted": dict(omitted),
        "late_out_of_order_team_rows_skipped": late_team_rows,
        "development": {key: summarize(value) for key, value in paired["development"].items()},
        "holdout": {key: summarize(value) for key, value in paired["holdout"].items()},
    }
    base, candidate = output["holdout"]["v091"], output["holdout"]["v092"]
    output["holdout_gain_outside_tiny_confidence_bands"] = _gain_outside_tiny_bands(
        paired["holdout"]["v091"], paired["holdout"]["v092"])
    if not base.get("n") or not candidate.get("n"):
        output["verdict"] = "NEUTRAL"
    else:
        stale_base = base["recency_broad"][">90d"]
        stale_candidate = candidate["recency_broad"][">90d"]
        stale_better = (stale_base["n"] > 0 and stale_candidate["n"] > 0 and
                        abs(stale_candidate["calibration_gap"]) < abs(stale_base["calibration_gap"]))
        ha_base, ha_candidate = base["ha"], candidate["ha"]
        promising = (candidate["multiclass_logloss"] < base["multiclass_logloss"] and
                     candidate["multiclass_brier"] < base["multiclass_brier"] and
                     ha_candidate["auc"] >= ha_base["auc"] - 0.01 and
                     candidate["accuracy"] >= base["accuracy"] - 0.01 and stale_better and
                     output["holdout_gain_outside_tiny_confidence_bands"] and late_team_rows == 0)
        output["verdict"] = "PROMISING" if promising else (
            "REJECT" if candidate["multiclass_logloss"] > base["multiclass_logloss"] and
            candidate["multiclass_brier"] > base["multiclass_brier"] else "NEUTRAL")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(output, indent=2, sort_keys=True) + "\n")
    return output
