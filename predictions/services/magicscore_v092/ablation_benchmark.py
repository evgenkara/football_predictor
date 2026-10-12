"""One paired, chronological replay for A/B/C/D and the frozen references."""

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

from .ablations import ABLATION_NAMES, ARTIFACT_NAMES
from .attack_defense import AttackDefenseState
from .benchmark import LABELS, _research_rows, summarize
from .features import FeatureState, finished_statistics
from .predictor import MagicscoreV092BatchContext, MagicscoreV092Predictor


EXPOSED_LABEL = "EXPOSED HOLDOUT — NOT VALID FOR MODEL SELECTION"
ALL_NAMES = ("v091", *ABLATION_NAMES, "combined")


def _delta(candidate, baseline):
    return {
        "multiclass_logloss": candidate["multiclass_logloss"] - baseline["multiclass_logloss"],
        "multiclass_brier": candidate["multiclass_brier"] - baseline["multiclass_brier"],
        "draw_auc": candidate["draw_auc"] - baseline["draw_auc"],
        "ha_auc": candidate["ha"]["auc"] - baseline["ha"]["auc"],
    }


def _classify(development, daily, name):
    base, candidate = development["v091"], development[name]
    if base["n"] < 500 or candidate["recency_broad"][">90d"]["n"] < 20 or len(daily) < 2:
        return "INCONCLUSIVE"
    ll = candidate["multiclass_logloss"] - base["multiclass_logloss"]
    brier = candidate["multiclass_brier"] - base["multiclass_brier"]
    daily_better = sum(day[name]["multiclass_logloss"] < day["v091"]["multiclass_logloss"]
                       for day in daily.values() if day[name]["n"] >= 20)
    daily_worse = sum(day[name]["multiclass_logloss"] > day["v091"]["multiclass_logloss"]
                      for day in daily.values() if day[name]["n"] >= 20)
    eligible_days = sum(day[name]["n"] >= 20 for day in daily.values())
    if eligible_days < 2:
        return "INCONCLUSIVE"
    if (ll < -0.001 and brier < 0 and daily_better > eligible_days / 2 and
            candidate["ha"]["auc"] >= base["ha"]["auc"] - 0.01):
        return "HELPFUL"
    if ll > 0.001 and brier > 0 and daily_worse > eligible_days / 2:
        return "HARMFUL"
    return "NEUTRAL"


def run_ablation_benchmark(output_root, combined_dir, baseline_dir, development_end,
                           evaluation_end, output_json, progress=None):
    output_path = Path(output_json)
    text_path = output_path.with_suffix(".txt")
    if output_path.exists() or text_path.exists():
        raise FileExistsError("Refusing to overwrite immutable ablation report")
    output_root = Path(output_root)
    predictors = {
        name: MagicscoreV092Predictor(output_root / ARTIFACT_NAMES[name], candidate=name)
        for name in ABLATION_NAMES
    }
    predictors["combined"] = MagicscoreV092Predictor(combined_dir)
    baseline = MagicscoreV091Predictor(baseline_dir)
    cutoff_text = baseline.manifest["fit_cutoff"]
    if any(predictor.manifest["fit_cutoff"] != cutoff_text for predictor in predictors.values()):
        raise ValueError("Ablation fit cutoffs differ from frozen v0.9.1")
    counts = {name: predictors[name].manifest["training_sample_count"]
              for name in (*ABLATION_NAMES, "combined")}
    if len(set(counts.values())) != 1:
        raise ValueError(f"Ablation and combined training sample counts differ: {counts}")
    cutoff = datetime.fromisoformat(cutoff_text)
    if not (cutoff < development_end < evaluation_end):
        raise ValueError("Invalid chronological evaluation boundaries")
    snapshots = list(MagicscorePredictionSnapshot.objects.filter(
        model_version=BASELINE_VERSION, snapshot_label="PROSPECTIVE", settled=True,
        settlement_status="SETTLED", data_cutoff__gt=cutoff,
        artifact_fit_cutoff=cutoff, kickoff__lt=evaluation_end,
        actual_outcome__in=LABELS,
    ).select_related("match").order_by("data_cutoff", "pk"))
    if not snapshots:
        raise ValueError("No paired settled prospective snapshots in evaluation window")
    first, last = snapshots[0].data_cutoff, snapshots[-1].data_cutoff
    cohort_digest = hashlib.sha256("\n".join(
        f"{row.pk}:{row.data_cutoff.isoformat()}:{row.actual_outcome}" for row in snapshots
    ).encode()).hexdigest()
    legacy_features = FeatureState(elo_decay=False)
    decayed_features = FeatureState(elo_decay=True)
    legacy_ad = AttackDefenseState(decay_enabled=False)
    decayed_ad = AttackDefenseState(decay_enabled=True)
    seen = set()
    last_team_kickoff = {}
    late_rows = 0

    def apply(statistics):
        nonlocal late_rows
        if statistics.match_id in seen:
            return
        match = statistics.match
        if any(match.start_timestamp < last_team_kickoff.get(team_id, match.start_timestamp)
               for team_id in (match.home_team_id, match.away_team_id)):
            late_rows += 1
            return
        seen.add(statistics.match_id)
        for state in (legacy_features, decayed_features):
            state.update(statistics)
        for state in (legacy_ad, decayed_ad):
            state.update(match.home_team_id, match.away_team_id, match.tournament_id,
                         int(match.home_score), int(match.away_score), match.start_timestamp)
        last_team_kickoff[match.home_team_id] = match.start_timestamp
        last_team_kickoff[match.away_team_id] = match.start_timestamp

    for index, statistics in enumerate(finished_statistics(
            before=first, available_before=first).iterator(chunk_size=3000), 1):
        apply(statistics)
        if progress and index % 100000 == 0:
            progress(f"benchmark history rows {index:,}")
    new_rows = iter(MatchStatistics.objects.filter(
        provider="api_football", match__status="finished", created_at__gte=first,
        created_at__lt=last, match__start_timestamp__lt=last,
        match__home_score__isnull=False, match__away_score__isnull=False,
    ).annotate(available_at=Greatest("created_at", "match__start_timestamp")
    ).select_related("match").order_by("available_at", "match_id", "id")
    .iterator(chunk_size=3000))
    upcoming = next(new_rows, None)
    paired = {"development": {name: [] for name in ALL_NAMES},
              "exposed_holdout": {name: [] for name in ALL_NAMES}}
    omitted = defaultdict(int)
    for index, snapshot in enumerate(snapshots, 1):
        as_of = snapshot.data_cutoff
        while upcoming is not None and upcoming.available_at < as_of:
            if upcoming.match.start_timestamp < as_of:
                apply(upcoming)
            upcoming = next(new_rows, None)
        match = snapshot.match
        if as_of >= match.start_timestamp:
            omitted["invalid_current_kickoff"] += 1
            continue
        if not legacy_features.ready(match.home_team_id, match.away_team_id):
            omitted["insufficient_history"] += 1
            continue
        inputs = legacy_features.build(match.home_team_id, match.away_team_id, as_of)
        period = "development" if snapshot.kickoff < development_end else "exposed_holdout"
        baseline_row = None
        for name in (*ABLATION_NAMES, "combined"):
            feature_state = decayed_features if name in ("elo-decay", "combined") else legacy_features
            ad_state = decayed_ad if name in ("ad-decay", "combined") else legacy_ad
            context = MagicscoreV092BatchContext(
                predictor=predictors[name], as_of=as_of,
                feature_state=feature_state, attack_defense_state=ad_state)
            prediction = context.predict(match)
            reference, candidate = _research_rows(snapshot, prediction, inputs)
            if baseline_row is None:
                baseline_row = reference
                baseline_row["day"] = snapshot.kickoff.date().isoformat()
                paired[period]["v091"].append(baseline_row)
            candidate["day"] = snapshot.kickoff.date().isoformat()
            paired[period][name].append(candidate)
        if progress and index % 250 == 0:
            progress(f"benchmark scored {index:,}/{len(snapshots):,}")

    development = {name: summarize(rows) for name, rows in paired["development"].items()}
    exposed = {name: summarize(rows) for name, rows in paired["exposed_holdout"].items()}
    days = sorted({row["day"] for row in paired["development"]["v091"]})
    daily = {day: {name: summarize([row for row in paired["development"][name]
                                    if row["day"] == day]) for name in ALL_NAMES}
             for day in days}
    if not development["v091"].get("n"):
        raise ValueError("No development samples")
    deltas = {name: _delta(development[name], development["v091"])
              for name in (*ABLATION_NAMES, "combined")}
    classifications = {name: _classify(development, daily, name) for name in ABLATION_NAMES}
    selectable = ("v091", *ABLATION_NAMES)
    raw_minimum = min(selectable, key=lambda name: development[name]["multiclass_logloss"])
    stable_choices = ("v091", *(name for name in ABLATION_NAMES
                                if classifications[name] == "HELPFUL"))
    selected = min(stable_choices, key=lambda name: development[name]["multiclass_logloss"])
    report = {
        "method": "Single paired prospective replay. Candidate selection uses development only.",
        "fit_cutoff": cutoff_text,
        "development_end": development_end.isoformat(),
        "evaluation_end": evaluation_end.isoformat(),
        "exposed_holdout_label": EXPOSED_LABEL,
        "snapshot_cohort_sha256": cohort_digest,
        "snapshots_available": len(snapshots),
        "omitted": dict(omitted),
        "late_out_of_order_team_rows_skipped": late_rows,
        "candidate_configs": {name: predictors[name].candidate.manifest_value()
                              for name in (*ABLATION_NAMES, "combined")},
        "artifact_sha256": {name: predictors[name].manifest["sha256"]
                            for name in (*ABLATION_NAMES, "combined")},
        "training_sample_counts": counts,
        "development": development,
        "development_daily": daily,
        "development_deltas_vs_v091": deltas,
        "development_classifications": classifications,
        "development_raw_logloss_minimum": raw_minimum,
        "development_logloss_selection": selected,
        "exposed_holdout": exposed,
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    text_path.write_text(format_text(report))
    return report


def format_text(report):
    lines = ["Magicscore v0.9.2 ablation research", report["method"],
             f"fit_cutoff={report['fit_cutoff']}",
             f"development_end={report['development_end']}",
             f"evaluation_end={report['evaluation_end']}",
             f"snapshots_available={report['snapshots_available']} omitted={report['omitted']}",
             f"late_out_of_order_team_rows_skipped={report['late_out_of_order_team_rows_skipped']}",
             "", "DEVELOPMENT (selection period)",
             "Candidate | N | Accuracy | Logloss | Brier | Draw AUC | Draw AP | H/A AUC | Δ Logloss | Δ Brier | Δ Draw AUC | Δ H/A AUC"]
    for name in ALL_NAMES:
        row = report["development"][name]
        delta = report["development_deltas_vs_v091"].get(name, {})
        lines.append(" | ".join(str(value) for value in (
            name, row["n"], row.get("accuracy"), row.get("multiclass_logloss"),
            row.get("multiclass_brier"), row.get("draw_auc"),
            row.get("draw_average_precision"), row.get("ha", {}).get("auc"),
            delta.get("multiclass_logloss"), delta.get("multiclass_brier"),
            delta.get("draw_auc"), delta.get("ha_auc"))))
    lines.extend(("", f"development_raw_logloss_minimum={report['development_raw_logloss_minimum']}",
                  f"development_logloss_selection={report['development_logloss_selection']}",
                  f"component_classifications={report['development_classifications']}",
                  "", "DAILY DEVELOPMENT"))
    for day, models in report["development_daily"].items():
        for name in ALL_NAMES:
            row = models[name]
            lines.append(f"{day} {name}: N={row['n']} accuracy={row.get('accuracy')} "
                         f"logloss={row.get('multiclass_logloss')} brier={row.get('multiclass_brier')}")
    for section in ("development", "exposed_holdout"):
        lines.extend(("", "DEVELOPMENT DIAGNOSTICS" if section == "development" else
                      report["exposed_holdout_label"]))
        for name in ALL_NAMES:
            row = report[section][name]
            lines.append(f"{name}: N={row['n']} accuracy={row.get('accuracy')} "
                         f"logloss={row.get('multiclass_logloss')} brier={row.get('multiclass_brier')} "
                         f"draw_rate={row.get('actual_draw_rate')} predicted_D={row.get('predicted_draw_count')} "
                         f"draw_AUC={row.get('draw_auc')} draw_AP={row.get('draw_average_precision')} "
                         f"P(D)|D={row.get('p_draw_actual_draw')} "
                         f"P(D)|non-D={row.get('p_draw_actual_non_draw')} H/A={row.get('ha')}")
            for bucket in ("recency_broad", "recency_bands", "confidence_bands"):
                lines.append(f"  {bucket}:")
                for label, group in row.get(bucket, {}).items():
                    lines.append(f"    {label}: N={group['n']} accuracy={group.get('accuracy')} "
                                 f"mean_confidence={group.get('mean_confidence')} "
                                 f"calibration_gap={group.get('calibration_gap')} "
                                 f"draw_rate={group.get('actual_draw_rate')}")
    return "\n".join(lines) + "\n"
