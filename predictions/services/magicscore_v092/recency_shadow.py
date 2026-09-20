"""Isolated paired prospective collection for the selected Recency A artifact."""

import hashlib
import json
import os
from pathlib import Path

import numpy as np
from django.db import IntegrityError, transaction
from django.utils import timezone

from predictions.models import MagicscorePredictionSnapshot
from predictions.services.magicscore_v091.constants import MODEL_VERSION as BASELINE_VERSION

from .constants import HIGH_CONFIDENCE_THRESHOLD
from .predictor import MagicscoreV092Predictor, RECENCY_SHADOW_VERSION


EXPERIMENT_ID = "recency_a_prospective_20260920"
SHADOW_LABEL = "RESEARCH_SHADOW"
DEFAULT_ARTIFACT_DIR = "artifacts/research/magicscore_v092_recency_aligned"
DEFAULT_EXPERIMENT_FILE = f"artifacts/research/{EXPERIMENT_ID}/experiment.json"
MIN_SETTLED = 1000
MIN_STALE_SETTLED = 75
DIAGNOSTIC_KEYS = (
    "home_days_since_last_match", "away_days_since_last_match",
    "home_mean_age_last5_days", "away_mean_age_last5_days",
    "home_matches_last_30d", "away_matches_last_30d",
    "home_matches_last_60d", "away_matches_last_60d",
    "home_matches_last_90d", "away_matches_last_90d",
    "home_raw_value_coverage", "away_raw_value_coverage",
    "home_elo_matches", "away_elo_matches",
    "max_days_since_last_match",
)


def manifest_sha256(predictor):
    return hashlib.sha256((predictor.artifact_dir / "manifest.json").read_bytes()).hexdigest()


def load_experiment(path, predictor):
    path = Path(path)
    if not path.exists():
        return None
    experiment = json.loads(path.read_text())
    expected = {
        "experiment_id": EXPERIMENT_ID,
        "candidate_model_version": RECENCY_SHADOW_VERSION,
        "artifact_manifest_sha256": manifest_sha256(predictor),
        "training_target_ids_sha256": predictor.manifest["training_universe"]["target_ids_sha256"],
    }
    for key, value in expected.items():
        if experiment.get(key) != value:
            raise ValueError(f"Experiment identity mismatch: {key}")
    started = timezone.datetime.fromisoformat(experiment["experiment_started_at"])
    if timezone.is_naive(started):
        raise ValueError("Experiment start must be timezone-aware")
    return experiment


def start_experiment(path, predictor, *, now=None):
    """Atomically persist the real activation time; never backdate old snapshots."""
    path = Path(path)
    existing = load_experiment(path, predictor)
    if existing is not None:
        return existing
    now = now or timezone.now()
    experiment = {
        "experiment_id": EXPERIMENT_ID,
        "experiment_started_at": now.isoformat(),
        "candidate_model_version": RECENCY_SHADOW_VERSION,
        "artifact_directory_identity": predictor.artifact_dir.name,
        "artifact_manifest_sha256": manifest_sha256(predictor),
        "artifact_file_sha256": predictor.manifest["sha256"],
        "training_target_ids_sha256": predictor.manifest["training_universe"]["target_ids_sha256"],
        "boundary_rule": "Only baseline PROSPECTIVE snapshots generated at or after experiment_started_at are eligible.",
        "validation_gate": {"paired_settled": MIN_SETTLED, "stale_over_90d_settled": MIN_STALE_SETTLED},
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        with temporary.open("x") as stream:
            json.dump(experiment, stream, indent=2, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(temporary, path)
        except FileExistsError:
            return load_experiment(path, predictor)
    finally:
        temporary.unlink(missing_ok=True)
    return experiment


def baseline_queryset(experiment, *, future_only=False, now=None):
    started = timezone.datetime.fromisoformat(experiment["experiment_started_at"])
    query = MagicscorePredictionSnapshot.objects.filter(
        model_version=BASELINE_VERSION, snapshot_label="PROSPECTIVE",
        generated_at__gte=started, data_cutoff__gt=timezone.datetime.fromisoformat(
            experiment["artifact_fit_cutoff"]),
    )
    if future_only:
        reference_time = now or timezone.now()
        query = query.filter(kickoff__gt=reference_time,
                             generated_at__lte=reference_time)
    return query


def _shadow_queryset():
    return MagicscorePredictionSnapshot.objects.filter(
        model_version=RECENCY_SHADOW_VERSION, snapshot_label=SHADOW_LABEL,
        metadata__experiment_id=EXPERIMENT_ID,
    )


def _diagnostics(context, match):
    values = context.feature_state.build(match.home_team_id, match.away_team_id,
                                         context.as_of)
    return {key: float(values[key]) if np.isfinite(values[key]) else None
            for key in DIAGNOSTIC_KEYS}


def _snapshot_values(baseline, result, predictor, diagnostics, generated_at):
    if result["model_version"] != RECENCY_SHADOW_VERSION:
        raise ValueError("Selected predictor returned the wrong model version")
    ad, sos, direct = result["attack_defense"], result["sos_poisson"], result["direct"]
    return {
        "match_id": baseline.match_id,
        "model_version": RECENCY_SHADOW_VERSION,
        "snapshot_label": SHADOW_LABEL,
        "kickoff": baseline.kickoff,
        "generated_at": generated_at,
        "data_cutoff": baseline.data_cutoff,
        "artifact_fit_cutoff": timezone.datetime.fromisoformat(predictor.manifest["fit_cutoff"]),
        "p_home": result["p_home"], "p_draw": result["p_draw"], "p_away": result["p_away"],
        "predicted_outcome": result["predicted_outcome"], "confidence": result["confidence"],
        "high_confidence": result["high_confidence"], "hc_threshold": HIGH_CONFIDENCE_THRESHOLD,
        "ad_p_home": ad["p_home"], "ad_p_draw": ad["p_draw"], "ad_p_away": ad["p_away"],
        "ad_lambda_home": ad["lambda_home"], "ad_lambda_away": ad["lambda_away"],
        "sos_p_home": sos["p_home"], "sos_p_draw": sos["p_draw"],
        "sos_p_away": sos["p_away"], "sos_lambda_home": sos["lambda_home"],
        "sos_lambda_away": sos["lambda_away"],
        "direct_p_home": direct["p_home"], "direct_p_draw": direct["p_draw"],
        "direct_p_away": direct["p_away"],
        "metadata": {
            "experiment_id": EXPERIMENT_ID,
            "baseline_snapshot_id": baseline.pk,
            "baseline_data_cutoff": baseline.data_cutoff.isoformat(),
            "artifact_directory_identity": predictor.artifact_dir.name,
            "artifact_manifest_sha256": manifest_sha256(predictor),
            "artifact_file_sha256": predictor.manifest["sha256"],
            "diagnostics": diagnostics,
            "feature_cutoff_rule": result["metadata"]["feature_cutoff_rule"],
        },
    }


def collect_shadow(*, artifact_dir=DEFAULT_ARTIFACT_DIR,
                   experiment_file=DEFAULT_EXPERIMENT_FILE, commit=False,
                   limit=None, progress=None, now=None):
    predictor = MagicscoreV092Predictor(artifact_dir, candidate="recency_aligned")
    now = now or timezone.now()
    experiment = load_experiment(experiment_file, predictor)
    if experiment is None:
        if not commit:
            return {"started": False, "eligible": 0, "created": 0, "skipped": 0,
                    "message": "Dry run: experiment not started; --commit will establish the prospective boundary."}
        experiment = start_experiment(experiment_file, predictor, now=now)
    experiment = dict(experiment, artifact_fit_cutoff=predictor.manifest["fit_cutoff"])
    query = baseline_queryset(experiment, future_only=True, now=now).select_related("match")
    query = query.order_by("data_cutoff", "pk")
    existing_match_ids = set(_shadow_queryset().values_list("match_id", flat=True))
    eligible = 0
    created = skipped = 0
    context = None
    context_cutoff = None
    for baseline in query.iterator(chunk_size=500):
        if baseline.match_id in existing_match_ids:
            skipped += 1
            continue
        if baseline.kickoff != baseline.match.start_timestamp:
            skipped += 1  # Fixture rescheduled after the frozen baseline snapshot.
            continue
        if baseline.match.status not in ("scheduled", "not_started", "upcoming"):
            skipped += 1
            continue
        if baseline.data_cutoff >= baseline.kickoff:
            skipped += 1
            continue
        eligible += 1
        if limit is not None and eligible > limit:
            break
        if not commit:
            continue
        if context_cutoff != baseline.data_cutoff:
            context = predictor.prepare_batch(baseline.data_cutoff)
            context_cutoff = baseline.data_cutoff
            if progress:
                progress(f"loaded context at {context_cutoff.isoformat()} "
                         f"history={context.feature_state.processed_matches:,}")
        try:
            result = context.predict(baseline.match)
            diagnostics = _diagnostics(context, baseline.match)
        except ValueError as exc:
            skipped += 1
            if progress:
                progress(f"SKIP baseline={baseline.pk}: {exc}")
            continue
        generated_at = timezone.now()
        if generated_at >= baseline.kickoff:
            skipped += 1
            continue
        values = _snapshot_values(baseline, result, predictor, diagnostics, generated_at)
        try:
            with transaction.atomic():
                MagicscorePredictionSnapshot.objects.create(**values)
        except IntegrityError:
            if _shadow_queryset().filter(match_id=baseline.match_id).exists():
                skipped += 1
                continue
            raise
        created += 1
        existing_match_ids.add(baseline.match_id)
        if progress:
            progress(f"PAIRED baseline={baseline.pk} match={baseline.match_id}")
    return {"started": True, "experiment_started_at": experiment["experiment_started_at"],
            "eligible": eligible, "created": created, "skipped": skipped,
            "dry_run": not commit}


def operational_status(*, experiment_file=DEFAULT_EXPERIMENT_FILE,
                       artifact_dir=DEFAULT_ARTIFACT_DIR):
    predictor = MagicscoreV092Predictor(artifact_dir, candidate="recency_aligned")
    experiment = load_experiment(experiment_file, predictor)
    if experiment is None:
        return {"experiment": EXPERIMENT_ID, "started": None,
                "eligible_baseline_snapshots": 0, "paired_predictions": 0,
                "pending": 0, "settled": 0, "stale_over_90d": 0}
    with_cutoff = dict(experiment, artifact_fit_cutoff=predictor.manifest["fit_cutoff"])
    rows = _shadow_queryset()
    stale = sum((row.metadata.get("diagnostics", {}).get("max_days_since_last_match") or 0) > 90
                for row in rows.only("metadata").iterator(chunk_size=1000))
    return {"experiment": EXPERIMENT_ID, "started": experiment["experiment_started_at"],
            "eligible_baseline_snapshots": baseline_queryset(with_cutoff).count(),
            "paired_predictions": rows.count(),
            "pending": rows.filter(settlement_status="PENDING").count(),
            "settled": rows.filter(settlement_status="SETTLED").count(),
            "stale_over_90d": stale}


def validation_gate(rows):
    settled = len(rows)
    stale = sum((row.metadata.get("diagnostics", {}).get("max_days_since_last_match") or 0) > 90
                for row in rows)
    return {"settled": settled, "required_settled": MIN_SETTLED,
            "stale_over_90d": stale, "required_stale_over_90d": MIN_STALE_SETTLED,
            "reached": settled >= MIN_SETTLED and stale >= MIN_STALE_SETTLED}
