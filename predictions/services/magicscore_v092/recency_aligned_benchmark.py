"""Development-only paired comparison of frozen v0.9.1 and both Recency A fits."""

import hashlib
import json
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from django.db.models.functions import Greatest

from football.models import MatchStatistics
from predictions.models import MagicscorePredictionSnapshot
from predictions.services.magicscore_v091.constants import MODEL_VERSION as BASELINE_VERSION
from predictions.services.magicscore_v091.predictor import MagicscoreV091Predictor

from .attack_defense import AttackDefenseState
from .benchmark import LABELS, _research_rows, summarize
from .features import FeatureState, finished_statistics
from .predictor import MagicscoreV092BatchContext, MagicscoreV092Predictor


NAMES = ("v091", "original_a", "aligned_a")


def run_aligned_development_benchmark(baseline_dir, original_dir, aligned_dir,
                                       development_end, output_json, progress=None):
    output = Path(output_json)
    txt = output.with_suffix(".txt")
    if output.exists() or txt.exists():
        raise FileExistsError("Refusing to overwrite aligned development report")
    baseline = MagicscoreV091Predictor(baseline_dir)
    original = MagicscoreV092Predictor(original_dir, candidate="recency")
    aligned = MagicscoreV092Predictor(aligned_dir, candidate="recency_aligned")
    cutoff_text = baseline.manifest["fit_cutoff"]
    if original.manifest["fit_cutoff"] != cutoff_text or aligned.manifest["fit_cutoff"] != cutoff_text:
        raise ValueError("Development artifacts have different fit cutoffs")
    cutoff = datetime.fromisoformat(cutoff_text)
    if development_end <= cutoff:
        raise ValueError("Development end precedes fit cutoff")
    snapshots = list(MagicscorePredictionSnapshot.objects.filter(
        model_version=BASELINE_VERSION, snapshot_label="PROSPECTIVE", settled=True,
        settlement_status="SETTLED", data_cutoff__gt=cutoff,
        artifact_fit_cutoff=cutoff, kickoff__lt=development_end,
        actual_outcome__in=LABELS,
    ).select_related("match").order_by("data_cutoff", "pk"))
    if not snapshots:
        raise ValueError("No paired development snapshots")
    first, last = snapshots[0].data_cutoff, snapshots[-1].data_cutoff
    cohort_digest = hashlib.sha256("\n".join(
        f"{row.pk}:{row.data_cutoff.isoformat()}:{row.actual_outcome}" for row in snapshots
    ).encode()).hexdigest()
    features = FeatureState(elo_decay=False)
    ad = AttackDefenseState(decay_enabled=False)
    seen = set()
    last_team_kickoff = {}
    late_rows = 0

    def apply(statistics):
        nonlocal late_rows
        if statistics.match_id in seen:
            return
        match = statistics.match
        if any(match.start_timestamp < last_team_kickoff.get(team, match.start_timestamp)
               for team in (match.home_team_id, match.away_team_id)):
            late_rows += 1
            return
        seen.add(statistics.match_id)
        features.update(statistics)
        ad.update(match.home_team_id, match.away_team_id, match.tournament_id,
                  int(match.home_score), int(match.away_score), match.start_timestamp)
        for team in (match.home_team_id, match.away_team_id):
            last_team_kickoff[team] = match.start_timestamp

    for index, statistics in enumerate(finished_statistics(
            before=first, available_before=first).iterator(chunk_size=3000), 1):
        apply(statistics)
        if progress and index % 100000 == 0:
            progress(f"development history rows {index:,}")
    new_rows = iter(MatchStatistics.objects.filter(
        provider="api_football", match__status="finished", created_at__gte=first,
        created_at__lt=last, match__start_timestamp__lt=last,
        match__home_score__isnull=False, match__away_score__isnull=False,
    ).annotate(available_at=Greatest("created_at", "match__start_timestamp")
    ).select_related("match").order_by("available_at", "match_id", "id")
    .iterator(chunk_size=3000))
    upcoming = next(new_rows, None)
    paired = {name: [] for name in NAMES}
    omitted = defaultdict(int)
    for index, snapshot in enumerate(snapshots, 1):
        as_of = snapshot.data_cutoff
        while upcoming is not None and upcoming.available_at < as_of:
            if upcoming.match.start_timestamp < as_of:
                apply(upcoming)
            upcoming = next(new_rows, None)
        match = snapshot.match
        if as_of >= match.start_timestamp:
            omitted["invalid_target_kickoff"] += 1
            continue
        if not features.ready(match.home_team_id, match.away_team_id):
            omitted["insufficient_history"] += 1
            continue
        inputs = features.build(match.home_team_id, match.away_team_id, as_of)
        day = snapshot.kickoff.date().isoformat()
        for name, predictor in (("original_a", original), ("aligned_a", aligned)):
            prediction = MagicscoreV092BatchContext(
                predictor=predictor, as_of=as_of,
                feature_state=features, attack_defense_state=ad,
            ).predict(match)
            reference, candidate = _research_rows(snapshot, prediction, inputs)
            if name == "original_a":
                reference["day"] = day
                paired["v091"].append(reference)
            candidate["day"] = day
            paired[name].append(candidate)
        if progress and index % 250 == 0:
            progress(f"development scored {index:,}/{len(snapshots):,}")
    overall = {name: summarize(rows) for name, rows in paired.items()}
    days = sorted({row["day"] for row in paired["v091"]})
    daily = {day: {name: summarize([row for row in paired[name] if row["day"] == day])
                   for name in NAMES} for day in days}
    substantive = [day for day in days if daily[day]["v091"]["n"] >= 20]
    leave_one_day_out = {}
    for day in substantive:
        base = summarize([row for row in paired["v091"] if row["day"] != day])
        candidate = summarize([row for row in paired["aligned_a"] if row["day"] != day])
        leave_one_day_out[day] = candidate["multiclass_logloss"] - base["multiclass_logloss"]
    base, candidate = overall["v091"], overall["aligned_a"]
    gate = {
        "logloss_lower": candidate["multiclass_logloss"] < base["multiclass_logloss"],
        "brier_lower": candidate["multiclass_brier"] < base["multiclass_brier"],
        "ha_auc_not_degraded": candidate["ha"]["auc"] >= base["ha"]["auc"],
        "day_stability": (len(substantive) >= 2 and
                          sum(daily[day]["aligned_a"]["multiclass_logloss"] <
                              daily[day]["v091"]["multiclass_logloss"]
                              for day in substantive) >= 2 and
                          all(delta < 0 for delta in leave_one_day_out.values())),
    }
    report = {
        "method": "Paired development replay only; exposed holdout is never queried",
        "fit_cutoff": cutoff_text, "development_end": development_end.isoformat(),
        "snapshot_cohort_sha256": cohort_digest, "snapshots_available": len(snapshots),
        "omitted": dict(omitted), "late_out_of_order_team_rows_skipped": late_rows,
        "artifact_sha256": {name: predictor.manifest["sha256"]
                            for name, predictor in (("original_a", original), ("aligned_a", aligned))},
        "training_sample_counts": {"v091": baseline.manifest["training_sample_count"],
                                   "original_a": original.manifest["training_sample_count"],
                                   "aligned_a": aligned.manifest["training_sample_count"]},
        "development": overall, "development_daily": daily,
        "leave_one_day_out_logloss_delta": leave_one_day_out,
        "gate": gate, "gate_pass": all(gate.values()),
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    lines = ["Recency A sample-aligned development benchmark", report["method"],
             f"fit_cutoff={cutoff_text}", f"snapshot_cohort_sha256={cohort_digest}",
             "Candidate | N | Accuracy | Logloss | Brier | Draw AUC | Draw AP | H/A AUC | H/A logloss | H/A Brier"]
    for name in NAMES:
        row = overall[name]
        lines.append(" | ".join(map(str, (name, row["n"], row["accuracy"],
            row["multiclass_logloss"], row["multiclass_brier"], row["draw_auc"],
            row["draw_average_precision"], row["ha"]["auc"],
            row["ha"]["logloss"], row["ha"]["brier"]))))
    lines.append("DAILY DEVELOPMENT")
    for day in days:
        lines.append(day + " " + " ".join(f"{name}:N={daily[day][name]['n']},LL={daily[day][name].get('multiclass_logloss')}"
                                      for name in NAMES))
    lines.append(f"leave_one_day_out_logloss_delta={leave_one_day_out}")
    lines.append(f"gate={gate} pass={report['gate_pass']}")
    txt.write_text("\n".join(lines) + "\n")
    return report
