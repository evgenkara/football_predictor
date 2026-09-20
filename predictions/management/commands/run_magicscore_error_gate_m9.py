"""M9 v1: time-safe error probability of the top M7R rich decision."""

import gzip
import json
from datetime import datetime, timezone
from pathlib import Path

import joblib
import numpy as np
from django.core.management.base import BaseCommand, CommandError
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

from predictions.services.model_arena.candidate_scorer_m7 import (
    RICH_FEATURES, load_frozen_m7r, predict_m7r, rich_vector, sha256,
)
from predictions.services.model_arena.error_gate_m9 import (
    FEATURES, breakdowns, choose_decisions, coverage_summaries, feature_vector,
    probability_metrics,
)


CUTOFF = datetime(2026, 9, 15, tzinfo=timezone.utc)
FOLD_DAYS = (7, 9, 11, 13)
SOURCE = Path("artifacts/model_arena/candidate_outcome_v2_backtest/candidate_outcome_v2_backtest.jsonl.gz")
M7_ROOT = Path("artifacts/model_arena/candidate_scorer_m7_v1")
OUTPUT = Path("artifacts/model_arena/error_gate_m9_v1")
MODEL_PARAMS = dict(C=1.0, solver="lbfgs", max_iter=3000, random_state=42)


def timestamp(row):
    value = datetime.fromisoformat(row["kickoff"])
    if value.tzinfo is None:
        raise CommandError("Naive kickoff timestamp")
    return value.astimezone(timezone.utc)


def load_rows(path):
    rows, seen, match_times = [], set(), {}
    with gzip.open(path, "rt", encoding="utf-8") as stream:
        for line in stream:
            if not line.strip():
                continue
            row = json.loads(line)
            if row["mode"] != "CLOSE" or row["rich_available"] is not True:
                continue
            match_id = int(row["match_id"])
            key = (match_id, row["outcome_key"])
            if key in seen:
                raise CommandError(f"Duplicate rich CLOSE candidate: {key}")
            seen.add(key)
            kickoff = timestamp(row)
            if match_id in match_times and match_times[match_id] != kickoff:
                raise CommandError(f"Match has inconsistent kickoffs: {match_id}")
            match_times[match_id] = kickoff
            if not 1.4 <= float(row["odds"]) <= 3.0:
                raise CommandError(f"Out-of-range odds: {key}")
            if row.get("hours_to_kickoff") is None:
                raise CommandError("hours_to_kickoff missing in source")
            rows.append(row)
    rows.sort(key=lambda row: (timestamp(row), int(row["match_id"]), int(row["outcome"])))
    return rows


def fit_model(rows, vector):
    x = np.asarray([vector(row) for row in rows], dtype=float)
    y = np.asarray([int(bool(row["hit"])) for row in rows], dtype=int)
    if not np.all(np.isfinite(x)) or len(set(y)) != 2:
        raise CommandError("Invalid fit matrix or single-class training target")
    model = Pipeline([("scale", StandardScaler()),
                      ("logistic", LogisticRegression(**MODEL_PARAMS))])
    model.fit(x, y)
    return model


def render(report):
    lines = ["MAGICSCORE M9 ERROR GATE v1", "", "TRAIN",
             f"  OOF decisions N: {report['train']['oof_decisions_n']}",
             f"  folds used/skipped: {report['train']['folds_used']}/{report['train']['folds_skipped']}"]
    for fold in report["folds"]:
        lines.append(f"  {fold['name']}: {fold['status']} train={fold['m7r_train_candidates']} "
                     f"predict={fold['prediction_candidates']} decisions={fold['decisions']}"
                     + (f" reason={fold['reason']}" if fold.get("reason") else ""))
    lines += ["", "VALIDATION", f"  {report['validation']['matches']} matches / "
              f"{report['validation']['decisions']} decisions", "", "ERROR PROBABILITY QUALITY",
              "MODEL            N   ERROR  MEAN_ERR       CAL        LL     BRIER      AUC"]
    for name in ("M7_BASE", "MARKET", "RICH", "M9"):
        m = report["quality"][name]
        auc = f"{m['roc_auc']:.4f}" if m["roc_auc"] is not None else "n/a"
        lines.append(f"{name:<14} {m['n']:4} {m['actual_error_rate']:7.4f} "
                     f"{m['mean_predicted_error']:9.4f} {m['calibration_gap']:9.4f} "
                     f"{m['logloss']:9.4f} {m['brier']:9.4f} {auc:>8}")
    for title, key in (("M9 SELECTIVE COVERAGE", "m9_coverage"),
                       ("M7 CONFIDENCE COVERAGE BASELINE", "m7_coverage")):
        lines += ["", title, "COV       N     ACC     ERR    ODDS    PROFIT     ROI   M7_PROB   M9_ERR"]
        for cov in ("100%", "75%", "50%", "25%", "10%"):
            item = report[key][cov]
            lines.append(f"{cov:>4} {item['n']:7} {item['accuracy']:7.4f} "
                         f"{item['error_rate']:7.4f} {item['average_odds']:7.3f} "
                         f"{item['profit_units']:9.2f} {item['roi']:7.4f} "
                         f"{item['mean_m7r_probability']:9.4f} "
                         f"{item['mean_m9_error_probability']:8.4f}")
    lines += ["", "DAILY AVAILABILITY (Europe/Kyiv; M9 ordering)",
              "descriptive only — too few days for product conclusions",
              "COV   DAYS   WITH_PICK   MEDIAN   MIN   MAX"]
    for cov in ("100%", "75%", "50%", "25%", "10%"):
        item = report["m9_coverage"][cov]
        d = item["daily_availability"]
        lines.append(f"{cov:>4} {d['number_of_calendar_days']:6} "
                     f"{d['days_with_at_least_1_pick']:11} "
                     f"{d['median_picks_per_day']:8.1f} "
                     f"{d['min_picks_per_day']:5} {d['max_picks_per_day']:5}")
    lines += ["", "TOP M9 STANDARDIZED COEFFICIENTS"]
    for item in report["top_standardized_coefficients"]:
        lines.append(f"  {item['feature']:<35} {item['coefficient']:+.5f}")
    lines += ["", "ERROR ANALYSIS (descriptive only)",
              "GROUP                    N    ERROR   M9_ERR"]
    for group in ("outcome", "odds", "disagreement_quintile"):
        items = report["error_analysis"][group]
        lines.append(group.upper())
        keys = (("H", "D", "A") if group == "outcome" else
                ("1.40-1.59", "1.60-1.79", "1.80-1.99", "2.00-2.24",
                 "2.25-2.49", "2.50-2.74", "2.75-3.00") if group == "odds" else
                ("1", "2", "3", "4", "5"))
        for key in keys:
            item = items[key]
            error = f"{item['actual_error_rate']:.4f}" if item["n"] else "n/a"
            predicted = f"{item['mean_m9_error_probability']:.4f}" if item["n"] else "n/a"
            lines.append(f"  {key:<22} {item['n']:4} {error:>8} {predicted:>8}")
    lines.append("")
    return "\n".join(lines)


class Command(BaseCommand):
    help = "Run research-only M9 uncertainty/error gate on M7R top-1 decisions."

    def add_arguments(self, parser):
        parser.add_argument("--source", default=str(SOURCE))
        parser.add_argument("--m7-root", default=str(M7_ROOT))
        parser.add_argument("--output-root", default=str(OUTPUT))

    def handle(self, *args, **options):
        source = Path(options["source"]).expanduser().resolve()
        m7_root = Path(options["m7_root"]).expanduser().resolve()
        root = Path(options["output_root"]).expanduser().resolve()
        if not source.is_file():
            raise CommandError(f"Missing source: {source}")
        model7, manifest7 = load_frozen_m7r(m7_root)
        source_hash = sha256(source)
        if source_hash != manifest7.get("source_sha256"):
            raise CommandError("Candidate source hash differs from M7 manifest")
        if manifest7.get("cutoff") != CUTOFF.isoformat():
            raise CommandError("Frozen M7R cutoff mismatch")
        if manifest7.get("rich_features") != list(RICH_FEATURES):
            raise CommandError("Frozen M7R feature mismatch")
        names = ("m9_model.joblib", "manifest.json", "m9_time_validation.json",
                 "m9_time_validation.txt", "m9_time_validation_predictions.jsonl.gz")
        if any((root / name).exists() for name in names):
            raise CommandError(f"Refusing to overwrite existing M9 artifact in {root}")
        rows = load_rows(source)
        if not rows:
            raise CommandError("No rich CLOSE candidates")
        train_ids = {int(r["match_id"]) for r in rows if timestamp(r) < CUTOFF}
        valid_rows = [r for r in rows if timestamp(r) >= CUTOFF]
        if train_ids & {int(r["match_id"]) for r in valid_rows}:
            raise CommandError("Match crosses training/validation boundary")
        if not valid_rows:
            raise CommandError("No validation candidates")
        folds, oof = [], []
        for day in FOLD_DAYS:
            start = datetime(2026, 9, day, tzinfo=timezone.utc)
            end = datetime(2026, 9, day + 2, tzinfo=timezone.utc)
            fit_rows = [r for r in rows if timestamp(r) < start]
            predict_rows = [r for r in rows if start <= timestamp(r) < end]
            entry = dict(name=f"fold_{(day - 7) // 2 + 1}", train_before=start.isoformat(),
                         predict_from=start.isoformat(), predict_until_exclusive=end.isoformat(),
                         m7r_train_candidates=len(fit_rows), prediction_candidates=len(predict_rows),
                         decisions=0)
            if {int(r["match_id"]) for r in fit_rows} & {int(r["match_id"]) for r in predict_rows}:
                raise CommandError("Fold has same match in fit/prediction")
            if len(fit_rows) < 500 or not predict_rows:
                entry.update(status="skipped", reason="M7R training <500 or empty prediction window")
            else:
                fold_model = fit_model(fit_rows, rich_vector)
                probabilities = predict_m7r(fold_model, predict_rows)
                decisions = choose_decisions(predict_rows, probabilities)
                entry.update(status="used", decisions=len(decisions))
                oof.extend(decisions)
            folds.append(entry)
        oof.sort(key=lambda r: (timestamp(r), int(r["match_id"])))
        if not oof or len(oof) != len({int(r["match_id"]) for r in oof}):
            raise CommandError("Invalid OOF decision set")
        if any(timestamp(r) >= CUTOFF for r in oof):
            raise CommandError("OOF row in validation")
        x_train = np.asarray([feature_vector(r) for r in oof])
        y_train = np.asarray([r["error_target"] for r in oof])
        if len(np.unique(y_train)) != 2:
            raise CommandError("M9 train has one target class")
        model9 = Pipeline([("scale", StandardScaler()),
                           ("logistic", LogisticRegression(**MODEL_PARAMS))])
        model9.fit(x_train, y_train)
        valid = choose_decisions(valid_rows, predict_m7r(model7, valid_rows))
        if any(timestamp(r) < CUTOFF for r in valid):
            raise CommandError("Validation starts before cutoff")
        x_valid = np.asarray([feature_vector(r) for r in valid])
        if not np.all(np.isfinite(x_valid)):
            raise CommandError("Non-finite validation features")
        if list(model9.named_steps["logistic"].classes_) != [0, 1]:
            raise CommandError("Unexpected M9 classes")
        m9_prob = model9.predict_proba(x_valid)[:, 1]
        for row, probability in zip(valid, m9_prob):
            row["m9_error_probability"] = float(probability)
        quality = {
            "M7_BASE": probability_metrics(valid, [1 - r["m7r_probability"] for r in valid]),
            "MARKET": probability_metrics(valid, [1 - r["market_probability"] for r in valid]),
            "RICH": probability_metrics(valid, [1 - r["rich_avg_probability"] for r in valid]),
            "M9": probability_metrics(valid, m9_prob),
        }
        coefficients = sorted((dict(feature=name, coefficient=float(value))
                               for name, value in zip(FEATURES, model9.named_steps["logistic"].coef_[0])),
                              key=lambda item: (-abs(item["coefficient"]), item["feature"]))
        report = dict(model_version="error_gate_m9_v1", train=dict(oof_decisions_n=len(oof),
                      folds_used=sum(f["status"] == "used" for f in folds),
                      folds_skipped=sum(f["status"] == "skipped" for f in folds)),
                      folds=folds, validation=dict(matches=len(valid), decisions=len(valid),
                      cutoff=CUTOFF.isoformat()), quality=quality,
                      primary_criterion_met=(quality["M9"]["logloss"] < quality["M7_BASE"]["logloss"]
                          and quality["M9"]["brier"] < quality["M7_BASE"]["brier"]),
                      m9_coverage=coverage_summaries(valid, "m9_error_probability"),
                      m7_coverage=coverage_summaries(valid, "m7r_probability", descending=True),
                      error_analysis=breakdowns(valid), top_standardized_coefficients=coefficients[:15],
                      limitation="Retrospective validation; short period. Daily availability is descriptive only — too few days for product conclusions.")
        ledger_keys = ("match_id", "kickoff", "outcome", "outcome_key", "odds", "hit",
                       "error_target", "market_probability", "rich_avg_probability",
                       "m7r_probability", "predicted_ev", "m9_error_probability",
                       "ev_gap_best_second", "probability_gap_best_second", "candidate_count")
        root.mkdir(parents=True, exist_ok=True)
        model_path = root / names[0]
        joblib.dump(model9, model_path)
        manifest = dict(model_version="error_gate_m9_v1", source=str(source),
                        source_sha256=source_hash, m7r_model=str(m7_root / "m7r_model.joblib"),
                        m7r_model_sha256=manifest7["m7r_sha256"], m9_model_sha256=sha256(model_path),
                        m9_features=list(FEATURES), walk_forward_folds=folds,
                        validation_cutoff=CUTOFF.isoformat(), model_parameters=MODEL_PARAMS,
                        random_split=False, hyperparameter_search=False, threshold_search=False,
                        uses_market_data=True, selected_candidates="one maximum predicted EV per match; ties: higher M7R probability, then H/D/A",
                        no_runner_up="second_best_ev=0; ev_gap_best_second=best_ev; second_best_probability=0; probability_gap_best_second=best_probability",
                        timing_feature="hours_to_kickoff from source; present on all eligible rows",
                        std_definition="numpy population standard deviation (ddof=0)")
        (root / names[1]).write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
        (root / names[2]).write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
        text_report = render(report)
        (root / names[3]).write_text(text_report)
        with (root / names[4]).open("wb") as raw:
            with gzip.GzipFile(fileobj=raw, mode="wb", mtime=0, filename="") as zipped:
                for row in valid:
                    zipped.write((json.dumps({key: row[key] for key in ledger_keys},
                                             sort_keys=True, separators=(",", ":")) + "\n").encode())
        self.stdout.write(text_report)
