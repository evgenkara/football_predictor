"""Fit Recency A on the reconstructed frozen v0.9.1 target universe."""

import json
from itertools import groupby
from pathlib import Path

from .ablations import config_for, feature_schemas
from .features import FeatureState, TrainingSample, finished_statistics
from .predictor import RECENCY_SHADOW_VERSION
from .training import fit_samples_and_save
from .training_universe_audit import _digest


def build_aligned_samples(cutoff, audit_json, progress=None):
    audit = json.loads(Path(audit_json).read_text())
    if audit["cutoff"] != cutoff.isoformat():
        raise ValueError("Training cutoff differs from universe audit")
    baseline = audit["universes"]["fit_available_sequential"]
    if baseline["count"] != audit["frozen_v091_manifest_count"]:
        raise ValueError("Cannot reconstruct frozen v0.9.1 training target count")
    target_ids = set(baseline["target_ids"])
    if len(target_ids) != baseline["count"]:
        raise ValueError("Training audit has duplicate target IDs")
    if _digest(target_ids) != baseline["sha256"]:
        raise ValueError("Training audit target ID hash mismatch")
    state = FeatureState(elo_decay=False)
    direct_schema, sos_schema = feature_schemas("recency_aligned")
    samples = []
    seen = set()
    rows = finished_statistics(before=cutoff, available_before=cutoff).iterator(chunk_size=3000)
    for _, simultaneous in groupby(rows, key=lambda row: row.match.start_timestamp):
        pending = []
        for statistics in simultaneous:
            if statistics.match_id in seen:
                continue
            seen.add(statistics.match_id)
            pending.append(statistics)
            match = statistics.match
            if match.id not in target_ids:
                continue
            # For the 17 same-kickoff readiness cases, the pre-kickoff
            # history has four matches. Include the target with that honest
            # history; never borrow another match result at this kickoff.
            features = state.build(match.home_team_id, match.away_team_id,
                                   match.start_timestamp)
            home_goals, away_goals = int(match.home_score), int(match.away_score)
            outcome = 0 if home_goals > away_goals else (1 if home_goals == away_goals else 2)
            samples.append(TrainingSample(
                match_id=match.id, kickoff=match.start_timestamp,
                home_goals=home_goals, away_goals=away_goals, outcome=outcome,
                direct_features=tuple(features[key] for key in direct_schema),
                sos_features=tuple(features[key] for key in sos_schema),
            ))
        for statistics in pending:
            state.update(statistics)
        if progress and state.processed_matches // 100000 != (
                state.processed_matches - len(pending)) // 100000:
            progress(f"aligned history rows {state.processed_matches:,}")
    actual_ids = {sample.match_id for sample in samples}
    if actual_ids != target_ids:
        raise ValueError(f"Aligned target IDs differ: missing={len(target_ids - actual_ids)}, "
                         f"extra={len(actual_ids - target_ids)}")
    return samples, {"name": "v091_aligned", "target_count": len(target_ids),
                     "target_ids_sha256": baseline["sha256"],
                     "source_audit": str(audit_json),
                     "history_availability": "MatchStatistics.created_at < fit_cutoff",
                     "same_kickoff_rule": "all target features read before any same-kickoff update",
                     "same_kickoff_partial_history_targets": len(
                         audit["fit_order_effect"]["sequential_only"])}


def fit_recency_aligned(cutoff, audit_json, output_dir, progress=None):
    samples, universe = build_aligned_samples(cutoff, audit_json, progress)
    direct_schema, sos_schema = feature_schemas("recency_aligned")
    if progress:
        progress(f"fitting recency_aligned: {len(samples):,} targets")
    return fit_samples_and_save(
        cutoff, output_dir, samples, direct_schema, sos_schema,
        candidate_config=config_for("recency_aligned"),
        model_version=RECENCY_SHADOW_VERSION, training_universe=universe,
    )
