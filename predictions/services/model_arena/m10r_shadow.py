"""Read-only frozen M10R scoring and prospective shadow helpers."""

import json
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import joblib
import numpy as np
from django.core.management.base import CommandError
from sklearn.preprocessing import StandardScaler

from .candidate_scorer_m7 import sha256
from .market_residual_m10 import (
    FEATURE_NAMES, L2_LAMBDA, MARKET_EPS, MarketResidualModel, top_one,
)


EXPERIMENT = "m10r_market_residual_shadow_v1"
RULES = {"M10R_EV00": 0.0, "M10R_EV02": 0.02,
         "M10R_EV05": 0.05, "M10R_EV10": 0.10}
M7_RULES = {"M7R_EV02": 0.02, "M7R_EV05": 0.05, "M7R_EV10": 0.10}
CHECKPOINTS = (50, 100, 250, 500, 1000)


def aware_time(value):
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError("Naive prospective timestamp")
    return parsed.astimezone(timezone.utc)


def load_frozen_m10r(root, expected_manifest_sha256=None):
    """Verify the research manifest/artifact and return the unchanged model."""
    root = Path(root)
    manifest_path, model_path = root / "manifest.json", root / "m10r_model.joblib"
    if not manifest_path.is_file() or not model_path.is_file():
        raise CommandError("M10R manifest/model missing")
    if expected_manifest_sha256 is not None and sha256(manifest_path) != expected_manifest_sha256:
        raise CommandError("M10R manifest hash mismatch")
    manifest = json.loads(manifest_path.read_text())
    if sha256(model_path) != manifest.get("m10r_model_sha256"):
        raise CommandError("M10R model hash mismatch")
    if (manifest.get("feature_names") != list(FEATURE_NAMES)
            or manifest.get("formulation") != "fixed_market_logit_offset"
            or manifest.get("market_logit_coefficient") != 1.0
            or manifest.get("market_eps") != MARKET_EPS
            or manifest.get("l2_lambda") != L2_LAMBDA):
        raise CommandError("M10R manifest schema/offset mismatch")
    model = joblib.load(model_path)
    if (not isinstance(model, MarketResidualModel)
            or not isinstance(model.scaler, StandardScaler)
            or not hasattr(model.scaler, "n_features_in_")
            or model.scaler.n_features_in_ != len(FEATURE_NAMES)
            or tuple(model.feature_names) != FEATURE_NAMES
            or model.market_eps != MARKET_EPS
            or model.regularization_lambda != L2_LAMBDA
            or not model.optimizer.get("success")
            or np.shape(model.coefficients) != (len(FEATURE_NAMES),)
            or not np.all(np.isfinite(model.coefficients))
            or not np.isfinite(model.intercept)
            or not np.all(np.isfinite(model.scaler.mean_))
            or not np.all(np.isfinite(model.scaler.scale_))):
        raise CommandError("M10R serialized model schema/values mismatch")
    return model, manifest


def predict_m10r(model, rows):
    probabilities = np.asarray(model.predict_proba(rows), dtype=float)
    if len(probabilities) != len(rows) or not np.all(np.isfinite(probabilities)):
        raise CommandError("Invalid M10R probabilities")
    if np.any((probabilities < 0) | (probabilities > 1)):
        raise CommandError("M10R probability outside [0,1]")
    return probabilities


def load_prospective_freeze(root, candidate_root):
    """Verify freeze, pinned assets, and the four fixed parallel rules."""
    root, candidate_root = Path(root), Path(candidate_root)
    path, sha_path = root / "prospective_freeze.json", root / "prospective_freeze.sha256"
    if not path.is_file() or not sha_path.is_file():
        raise CommandError("M10R prospective freeze missing")
    expected = sha_path.read_text().strip().split()[0]
    actual = sha256(path)
    if actual != expected:
        raise CommandError("M10R prospective freeze hash mismatch")
    freeze = json.loads(path.read_text())
    if (freeze.get("experiment") != EXPERIMENT
            or any(freeze.get(key) is not True for key in
                   ("no_backfill", "candidate_frozen_after_m10_freeze_only",
                    "no_model_changes", "no_threshold_changes"))
            or {key: value.get("predicted_ev_min") for key, value in
                freeze.get("rules", {}).items()} != RULES
            or freeze.get("m7r_comparison_thresholds") != M7_RULES
            or freeze.get("checkpoints") != list(CHECKPOINTS)):
        raise CommandError("M10R prospective policy mismatch")
    aware_time(freeze["frozen_at"])
    expected_paths = (
        (freeze["m10r_model"]["path"], root / "m10r_model.joblib"),
        (freeze["manifest"]["path"], root / "manifest.json"),
        (freeze["candidate_outcome_v2"]["freeze_path"], candidate_root / "freeze.json"),
    )
    if any(Path(pinned).resolve() != actual_path.resolve()
           for pinned, actual_path in expected_paths):
        raise CommandError("M10R prospective freeze asset path mismatch")
    pinned = ((root / "m10r_model.joblib", freeze["m10r_model"]["sha256"]),
              (root / "manifest.json", freeze["manifest"]["sha256"]),
              (candidate_root / "freeze.json", freeze["candidate_outcome_v2"]["freeze_sha256"]),
              (Path(freeze["m7r_model"]["path"]), freeze["m7r_model"]["sha256"]))
    for asset, asset_hash in pinned:
        if not asset.is_file() or sha256(asset) != asset_hash:
            raise CommandError(f"Frozen shadow asset changed: {asset}")
    candidate_sha_path = candidate_root / "freeze.sha256"
    if (not candidate_sha_path.is_file()
            or candidate_sha_path.read_text().strip().split()[0]
            != freeze["candidate_outcome_v2"]["freeze_sha256"]):
        raise CommandError("Candidate v2 freeze sidecar hash mismatch")
    return freeze, actual


def new_rich_candidates(rows, existing_keys, freeze_time, candidate_freeze_hash):
    """Only newly frozen rich rows; first match/outcome observation wins."""
    seen = set(existing_keys)
    selected = []
    for row in rows:
        frozen_at = aware_time(row["frozen_at"])
        if frozen_at < freeze_time or row.get("rich_avg_probability") is None:
            continue
        if row.get("freeze_sha256") != candidate_freeze_hash:
            raise ValueError("Candidate v2 freeze hash mismatch in row")
        key = (int(row["match_id"]), int(row["outcome"]))
        if key in seen:
            continue
        seen.add(key)
        selected.append(row)
    selected.sort(key=lambda row: (aware_time(row["frozen_at"]),
                                   int(row["match_id"]), int(row["outcome"])))
    return selected


def select_top_one(rows, probability_key, threshold):
    """Maximum one selection per match, stable EV/probability/H-D-A order."""
    return [row for row in top_one(rows, probability_key)
            if float(row[probability_key]) * float(row["odds"]) - 1 >= threshold]


def daily_availability(all_rows, picks):
    tz = ZoneInfo("Europe/Kyiv")
    def local_day(row):
        return aware_time(row["kickoff"]).astimezone(tz).date().isoformat()
    days = sorted({local_day(row) for row in all_rows})
    counts = {day: 0 for day in days}
    for row in picks:
        counts[local_day(row)] += 1
    values = list(counts.values())
    return dict(calendar_days_represented=len(days),
                days_with_at_least_1_pick=sum(n >= 1 for n in values),
                days_with_at_least_3_picks=sum(n >= 3 for n in values),
                days_with_at_least_5_picks=sum(n >= 5 for n in values),
                days_with_at_least_10_picks=sum(n >= 10 for n in values),
                median_picks_per_day=float(np.median(values)) if values else None,
                min_picks_per_day=min(values) if values else None,
                max_picks_per_day=max(values) if values else None)
