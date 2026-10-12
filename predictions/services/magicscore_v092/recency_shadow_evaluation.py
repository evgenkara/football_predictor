"""One gated paired evaluation of the clean Recency A prospective cohort."""

import json
from pathlib import Path

import numpy as np
from django.utils import timezone

from predictions.models import MagicscorePredictionSnapshot
from predictions.services.magicscore_v091.constants import MODEL_VERSION as BASELINE_VERSION

from .benchmark import LABELS, summarize
from .predictor import MagicscoreV092Predictor
from .recency_shadow import (
    DEFAULT_ARTIFACT_DIR, DEFAULT_EXPERIMENT_FILE, EXPERIMENT_ID,
    _shadow_queryset, load_experiment, validation_gate,
)


BOOTSTRAP_SEED = 20260920
BOOTSTRAP_REPLICATES = 2000


def paired_settled_rows(experiment):
    """Return validated 1:1 rows; any broken pair is an error, not a sample."""
    started = timezone.datetime.fromisoformat(experiment["experiment_started_at"])
    candidates = list(_shadow_queryset().filter(
        settlement_status="SETTLED", actual_outcome__in=LABELS,
    ).order_by("pk"))
    ids = [row.metadata.get("baseline_snapshot_id") for row in candidates]
    baseline_by_id = MagicscorePredictionSnapshot.objects.in_bulk(ids)
    pairs = []
    for candidate in candidates:
        baseline = baseline_by_id.get(candidate.metadata.get("baseline_snapshot_id"))
        if baseline is None:
            raise ValueError(f"Shadow {candidate.pk} has no baseline snapshot")
        if (baseline.model_version != BASELINE_VERSION or
                baseline.snapshot_label != "PROSPECTIVE" or
                baseline.generated_at < started or candidate.generated_at < started or
                candidate.generated_at < baseline.generated_at or
                baseline.match_id != candidate.match_id or
                baseline.data_cutoff != candidate.data_cutoff or
                baseline.kickoff != candidate.kickoff or
                baseline.settlement_status != "SETTLED" or
                baseline.actual_outcome != candidate.actual_outcome or
                candidate.metadata.get("artifact_manifest_sha256") !=
                experiment["artifact_manifest_sha256"]):
            raise ValueError(f"Shadow {candidate.pk} has an invalid baseline pair")
        pairs.append((baseline, candidate))
    return pairs


def _research_row(snapshot, diagnostics):
    coverage = np.mean((diagnostics["home_raw_value_coverage"],
                        diagnostics["away_raw_value_coverage"]))
    return {"actual": snapshot.actual_outcome,
            "probabilities": (snapshot.p_home, snapshot.p_draw, snapshot.p_away),
            "recency": diagnostics["max_days_since_last_match"],
            "coverage": float(coverage)}


def paired_bootstrap(pairs, *, seed=BOOTSTRAP_SEED, replicates=BOOTSTRAP_REPLICATES):
    """Resample match pairs together; delta is candidate minus baseline."""
    truth = np.asarray([LABELS.index(candidate.actual_outcome) for _, candidate in pairs])
    baseline = np.asarray([(row.p_home, row.p_draw, row.p_away) for row, _ in pairs])
    candidate = np.asarray([(row.p_home, row.p_draw, row.p_away) for _, row in pairs])
    indices = np.arange(len(pairs))
    losses = {
        "delta_logloss": np.log(np.clip(baseline[indices, truth], 1e-9, 1)) -
                         np.log(np.clip(candidate[indices, truth], 1e-9, 1)),
        "delta_brier": np.sum((candidate - np.eye(3)[truth]) ** 2, axis=1) -
                       np.sum((baseline - np.eye(3)[truth]) ** 2, axis=1),
        "delta_accuracy": (candidate.argmax(axis=1) == truth).astype(float) -
                          (baseline.argmax(axis=1) == truth).astype(float),
    }
    rng = np.random.default_rng(seed)
    draws = rng.integers(0, len(pairs), size=(replicates, len(pairs)))
    return {name: {"mean": float(values.mean()),
                   "ci95": [float(value) for value in np.percentile(
                       values[draws].mean(axis=1), (2.5, 97.5))]}
            for name, values in losses.items()}


def evaluate_shadow(*, artifact_dir=DEFAULT_ARTIFACT_DIR,
                    experiment_file=DEFAULT_EXPERIMENT_FILE,
                    output_json="artifacts/magicscore_v092_recency_shadow_final.json"):
    predictor = MagicscoreV092Predictor(artifact_dir, candidate="recency_aligned")
    experiment = load_experiment(experiment_file, predictor)
    if experiment is None:
        return {"gate": {"settled": 0, "required_settled": 1000,
                         "stale_over_90d": 0, "required_stale_over_90d": 75,
                         "reached": False}, "report": None}
    pairs = paired_settled_rows(experiment)
    gate = validation_gate([candidate for _, candidate in pairs])
    if not gate["reached"]:
        return {"gate": gate, "report": None}
    output = Path(output_json)
    text_output = output.with_suffix(".txt")
    if output.exists() or text_output.exists():
        raise FileExistsError("Refusing to overwrite final prospective report")
    baseline_rows = []
    candidate_rows = []
    for baseline, candidate in pairs:
        diagnostics = candidate.metadata["diagnostics"]
        baseline_rows.append(_research_row(baseline, diagnostics))
        candidate_rows.append(_research_row(candidate, diagnostics))
    baseline_metrics = summarize(baseline_rows)
    candidate_metrics = summarize(candidate_rows)
    report = {
        "experiment_id": EXPERIMENT_ID,
        "experiment_started_at": experiment["experiment_started_at"],
        "method": "One clean prospective cohort; exact baseline snapshot and data_cutoff pairing",
        "gate": gate,
        "artifact_manifest_sha256": experiment["artifact_manifest_sha256"],
        "baseline": baseline_metrics,
        "recency_a": candidate_metrics,
        "paired_delta_candidate_minus_baseline": paired_bootstrap(pairs),
        "acceptance_rule": "Review lower paired logloss and Brier, nonmaterial H/A AUC and accuracy changes, and subgroup concentration. No automatic promotion.",
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    text_output.write_text(
        f"Experiment {EXPERIMENT_ID}\nStarted {experiment['experiment_started_at']}\n"
        f"Paired settled {gate['settled']}; stale >90d {gate['stale_over_90d']}\n"
        f"v0.9.1 {json.dumps(baseline_metrics, sort_keys=True)}\n"
        f"Recency A {json.dumps(candidate_metrics, sort_keys=True)}\n"
        f"Paired uncertainty {json.dumps(report['paired_delta_candidate_minus_baseline'], sort_keys=True)}\n"
        "No automatic production promotion.\n"
    )
    return {"gate": gate, "report": report}
