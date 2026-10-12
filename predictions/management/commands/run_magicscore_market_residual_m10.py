"""Research-only M10R rich candidate scorer with fixed market offset."""

import gzip
import json
from datetime import datetime, timezone
from pathlib import Path

import joblib
import numpy as np
from django.core.management.base import BaseCommand, CommandError

from predictions.management.commands.run_magicscore_candidate_scorer_m7 import load_close_rows
from predictions.services.model_arena.candidate_scorer_m7 import (
    load_frozen_m7r, predict_m7r, sha256,
)
from predictions.services.model_arena.market_residual_m10 import (
    FEATURE_NAMES, L2_LAMBDA, MARKET_EPS, ODDS_BINS, THRESHOLDS,
    fit_model, probability_metrics, residual_analysis, selection_summaries, top_one,
)


CUTOFF = datetime(2026, 9, 15, tzinfo=timezone.utc)
SOURCE = Path("artifacts/model_arena/candidate_outcome_v2_backtest/candidate_outcome_v2_backtest.jsonl.gz")
M7_ROOT = Path("artifacts/model_arena/candidate_scorer_m7_v1")
OUTPUT = Path("artifacts/model_arena/market_residual_m10_v1")
ARTIFACT_NAMES = ("m10r_model.joblib", "manifest.json", "m10_time_validation.json",
                  "m10_time_validation.txt", "m10_time_validation_predictions.jsonl.gz")


def kickoff(row):
    value = datetime.fromisoformat(row["kickoff"])
    if value.tzinfo is None:
        raise ValueError("Naive kickoff")
    return value.astimezone(timezone.utc)


def time_split(rows, cutoff=CUTOFF):
    train = [row for row in rows if kickoff(row) < cutoff]
    valid = [row for row in rows if kickoff(row) >= cutoff]
    train_ids = {int(row["match_id"]) for row in train}
    valid_ids = {int(row["match_id"]) for row in valid}
    if train_ids & valid_ids:
        raise ValueError("Match appears on both sides of cutoff")
    if not train or not valid:
        raise ValueError("Empty train or validation split")
    return train, valid


def render(report):
    lines = ["MAGICSCORE M10 MARKET RESIDUAL v1", "", "TRAIN",
             f"  candidates: {report['train']['candidates']}",
             f"  matches: {report['train']['matches']}",
             f"  hit rate: {report['train']['hit_rate']:.4f}", "",
             "VALIDATION", f"  candidates: {report['validation']['candidates']}",
             f"  matches: {report['validation']['matches']}",
             f"  hit rate: {report['validation']['hit_rate']:.4f}", "",
             "OPTIMIZER", f"  success: {report['optimizer']['success']}",
             f"  iterations: {report['optimizer']['iterations']}",
             f"  objective: {report['optimizer']['objective']:.6f}",
             f"  message: {report['optimizer']['message']}", "",
             "PROBABILITY QUALITY",
             "MODEL          N      HIT   MEAN_P      CAL       LL    BRIER      AUC"]
    for name in ("MARKET", "FP3_AVG", "RICH_AVG", "ALL5_AVG", "M7R", "M10R"):
        item = report["quality"][name]
        auc = f"{item['roc_auc']:.4f}" if item["roc_auc"] is not None else "n/a"
        lines.append(f"{name:<11} {item['n']:5} {item['actual_hit_rate']:8.4f} "
                     f"{item['mean_predicted_probability']:8.4f} "
                     f"{item['calibration_gap']:8.4f} {item['logloss']:8.4f} "
                     f"{item['brier']:8.4f} {auc:>8}")
    lines += ["", "M10 DELTA (M10R minus baseline; negative LL/Brier is better)"]
    for baseline in ("MARKET", "M7R"):
        delta = report["delta"][baseline]
        lines.append(f"  vs {baseline:<6} LL={delta['logloss']:+.5f} "
                     f"Brier={delta['brier']:+.5f} AUC={delta['roc_auc']:+.5f}")
    lines.append(f"  primary criterion vs MARKET: {report['primary_success']}")
    lines.append(f"  strong criterion vs M7R: {report['strong_success']}")
    stats = report["residual_analysis"]["distribution"]
    lines += ["", "RESIDUAL CORRECTION (log-odds)",
              "  " + "  ".join(f"{name}={stats[name]:+.4f}" for name in
                             ("mean", "median", "std", "p05", "p25", "p75", "p95"))]
    lines += ["", "CORRECTION BY OUTCOME", "GROUP       N     MEAN    MEDIAN"]
    for key in ("H", "D", "A"):
        item = report["residual_analysis"]["outcome"][key]
        lines.append(f"{key:<8} {item['n']:5} {item['mean_correction']:+8.4f} "
                     f"{item['median_correction']:+9.4f}")
    lines += ["", "CORRECTION BY ODDS", "BAND           N     MEAN    MEDIAN"]
    for key, _, _ in ODDS_BINS:
        item = report["residual_analysis"]["odds"][key]
        lines.append(f"{key:<12} {item['n']:5} {item['mean_correction']:+8.4f} "
                     f"{item['median_correction']:+9.4f}")
    lines += ["", "M7R vs M10R TOP-1 EV SELECTION",
              "THR    M7R_N M7R_ACC M7R_ROI  M10_N M10_ACC M10_ROI  M10_ODDS M10_P M10_EV M10_PROFIT"]
    for threshold in THRESHOLDS:
        key = f"{threshold:.2f}"
        old, new = report["selection"]["M7R"][key], report["selection"]["M10R"][key]
        fmt = lambda v: f"{v:.4f}" if v is not None else "n/a"
        lines.append(f"{key:>4} {old['n']:8} {fmt(old['hit_rate']):>7} {fmt(old['roi']):>7} "
                     f"{new['n']:6} {fmt(new['hit_rate']):>7} {fmt(new['roi']):>7} "
                     f"{fmt(new['average_odds']):>9} {fmt(new['mean_probability']):>5} "
                     f"{fmt(new['mean_predicted_ev']):>6} {new['profit_units']:10.2f}")
    lines += ["", "DAILY AVAILABILITY (Europe/Kyiv; M10R selections)",
              "DESCRIPTIVE ONLY — too few validation days for product conclusions",
              "THR   DAYS WITH_PICK MEDIAN MIN MAX"]
    for threshold in THRESHOLDS:
        key = f"{threshold:.2f}"
        item = report["selection"]["M10R"][key]["daily_availability"]
        lines.append(f"{key:>4} {item['calendar_days']:5} "
                     f"{item['days_with_at_least_1_pick']:9} "
                     f"{item['median_picks_per_day']:6.1f} "
                     f"{item['min_picks_per_day']:3} {item['max_picks_per_day']:3}")
    lines += ["", "TOP STANDARDIZED CORRECTION COEFFICIENTS"]
    for item in report["top_coefficients"]:
        lines.append(f"  {item['feature']:<35} {item['coefficient']:+.5f}")
    lines += ["", "CORRECTION CALIBRATION (descriptive log-odds buckets)",
              "BUCKET           N     HIT MARKET_P   M10_P   M10_LL MARKET_LL"]
    for key in ("<=-0.50", "-0.50..-0.25", "-0.25..0", "0..+0.25", "+0.25..+0.50", ">=+0.50"):
        item = report["residual_analysis"]["correction_calibration"][key]
        fmt = lambda value: f"{value:.4f}" if value is not None else "n/a"
        lines.append(f"{key:<15} {item['n']:4} {fmt(item['hit_rate']):>7} "
                     f"{fmt(item['market_mean_probability']):>8} "
                     f"{fmt(item['m10_mean_probability']):>7} "
                     f"{fmt(item['m10_logloss']):>8} {fmt(item['market_logloss']):>9}")
    lines.append("")
    return "\n".join(lines)


class Command(BaseCommand):
    help = "Run M10R market-offset rich Candidate Outcome experiment."

    def add_arguments(self, parser):
        parser.add_argument("--source", default=str(SOURCE))
        parser.add_argument("--m7-root", default=str(M7_ROOT))
        parser.add_argument("--output-root", default=str(OUTPUT))

    def handle(self, *args, **options):
        source = Path(options["source"]).expanduser().resolve()
        m7_root = Path(options["m7_root"]).expanduser().resolve()
        root = Path(options["output_root"]).expanduser().resolve()
        if not source.is_file():
            raise CommandError(f"Source missing: {source}")
        if any((root / name).exists() for name in ARTIFACT_NAMES):
            raise CommandError(f"Refusing to overwrite M10R artifacts in {root}")
        m7r, m7_manifest = load_frozen_m7r(m7_root)
        source_hash = sha256(source)
        if source_hash != m7_manifest.get("source_sha256"):
            raise CommandError("M7R source hash mismatch")
        if m7_manifest.get("cutoff") != CUTOFF.isoformat():
            raise CommandError("M7R cutoff mismatch")
        all_rows = load_close_rows(source)
        rich_rows = [row for row in all_rows if row["rich_available"] is True]
        rich_rows.sort(key=lambda row: (kickoff(row), int(row["match_id"]), int(row["outcome"])))
        train, valid = time_split(rich_rows)
        if len({(int(row["match_id"]), int(row["outcome"])) for row in rich_rows}) != len(rich_rows):
            raise CommandError("Duplicate rich candidate")
        model = fit_model(train)
        if not model.optimizer["success"]:
            raise CommandError("M10R optimizer failed")
        m10_probs = model.predict_proba(valid)
        m7_probs = predict_m7r(m7r, valid)
        corrections = model.correction(valid)
        if not np.all(np.isfinite(m10_probs)) or not np.all(np.isfinite(corrections)):
            raise CommandError("Non-finite predictions/corrections")
        for row, m7p, m10p, correction in zip(valid, m7_probs, m10_probs, corrections):
            row["m7r_probability"] = float(m7p)
            row["m10r_probability"] = float(m10p)
            row["m10_logit_correction"] = float(correction)
            row["m7r_predicted_ev"] = float(m7p * row["odds"] - 1)
            row["m10r_predicted_ev"] = float(m10p * row["odds"] - 1)
        quality = {
            name: probability_metrics(valid, probabilities)
            for name, probabilities in (
                ("MARKET", [row["market_probability"] for row in valid]),
                ("FP3_AVG", [row["fp3_avg_probability"] for row in valid]),
                ("RICH_AVG", [row["rich_avg_probability"] for row in valid]),
                ("ALL5_AVG", [row["all5_avg_probability"] for row in valid]),
                ("M7R", m7_probs), ("M10R", m10_probs),
            )
        }
        delta = {baseline: {metric: quality["M10R"][metric] - quality[baseline][metric]
                            for metric in ("logloss", "brier", "roc_auc")}
                 for baseline in ("MARKET", "M7R")}
        selections = {name: selection_summaries(top_one(valid, key), key, valid)
                      for name, key in (("M7R", "m7r_probability"), ("M10R", "m10r_probability"))}
        coefficients = sorted((dict(feature=name, coefficient=float(value))
                               for name, value in zip(FEATURE_NAMES, model.coefficients)),
                              key=lambda item: (-abs(item["coefficient"]), item["feature"]))
        report = dict(experiment="market_residual_m10_v1",
                      train=dict(candidates=len(train), matches=len({row["match_id"] for row in train}),
                                 hit_rate=float(np.mean([row["hit"] for row in train]))),
                      validation=dict(candidates=len(valid), matches=len({row["match_id"] for row in valid}),
                                      hit_rate=float(np.mean([row["hit"] for row in valid]))),
                      optimizer=model.optimizer, quality=quality, delta=delta,
                      primary_success=(delta["MARKET"]["logloss"] < 0 and delta["MARKET"]["brier"] < 0),
                      strong_success=(delta["M7R"]["logloss"] < 0 and delta["M7R"]["brier"] < 0),
                      residual_analysis=residual_analysis(valid), selection=selections,
                      top_coefficients=coefficients[:15],
                      limitation="Retrospective validation over a few days; selection, ROI and daily availability descriptive only.")
        root.mkdir(parents=True, exist_ok=True)
        model_path = root / ARTIFACT_NAMES[0]
        joblib.dump(model, model_path)
        manifest = dict(experiment="market_residual_m10_v1", source=str(source),
                        source_sha256=source_hash, m7r_model_path=str(m7_root / "m7r_model.joblib"),
                        m7r_model_sha256=m7_manifest["m7r_sha256"],
                        m10r_model_sha256=sha256(model_path), feature_names=list(FEATURE_NAMES),
                        cutoff=CUTOFF.isoformat(), train_n=len(train), validation_n=len(valid),
                        formulation="fixed_market_logit_offset", market_logit_coefficient=1.0,
                        market_eps=MARKET_EPS, l2_lambda=L2_LAMBDA,
                        l2_definition="sum negative log likelihood + 0.5 * lambda * sum(beta^2); intercept unpenalized",
                        optimizer=model.optimizer, random_split=False,
                        hyperparameter_search=False, threshold_search=False, uses_market_data=True)
        (root / ARTIFACT_NAMES[1]).write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
        (root / ARTIFACT_NAMES[2]).write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
        text_report = render(report)
        (root / ARTIFACT_NAMES[3]).write_text(text_report)
        ledger_keys = ("match_id", "kickoff", "outcome", "outcome_key", "hit", "odds",
                       "market_probability", "fp3_avg_probability", "rich_avg_probability",
                       "all5_avg_probability", "m7r_probability", "m10r_probability",
                       "m10_logit_correction", "m7r_predicted_ev", "m10r_predicted_ev")
        with (root / ARTIFACT_NAMES[4]).open("wb") as raw:
            with gzip.GzipFile(fileobj=raw, mode="wb", filename="", mtime=0) as compressed:
                for row in valid:
                    compressed.write((json.dumps({key: row[key] for key in ledger_keys},
                                                 separators=(",", ":"), sort_keys=True) + "\n").encode())
        self.stdout.write(text_report)
