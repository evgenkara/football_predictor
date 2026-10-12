"""M11 v1: OOF-trained softmax routing of MARKET, M7R and M10R."""

import gzip
import json
from datetime import datetime, timezone
from pathlib import Path

import joblib
import numpy as np
from django.core.management.base import BaseCommand, CommandError

from predictions.management.commands.run_magicscore_candidate_scorer_m7 import (
    fit_binary_model, load_close_rows,
)
from predictions.management.commands.run_magicscore_market_residual_m10 import time_split
from predictions.services.model_arena.candidate_scorer_m7 import (
    load_frozen_m7r, predict_m7r, rich_vector, sha256,
)
from predictions.services.model_arena.m10r_shadow import (
    daily_availability, load_frozen_m10r, predict_m10r,
)
from predictions.services.model_arena.market_residual_m10 import (
    ODDS_BINS, THRESHOLDS, fit_model as fit_m10r,
    probability_metrics, selection_summaries, top_one,
)
from predictions.services.model_arena.regime_router_m11 import (
    DISAGREEMENT_BINS, EPS, EXPERTS, FEATURE_NAMES, L2_LAMBDA,
    expert_matrix, fit_dynamic, fit_static, regime_breakdowns, weight_analysis,
)


CUTOFF = datetime(2026, 9, 15, tzinfo=timezone.utc)
FOLD_START_DAYS = (7, 9, 11, 13)
SOURCE = Path("artifacts/model_arena/candidate_outcome_v2_backtest/candidate_outcome_v2_backtest.jsonl.gz")
M7_ROOT = Path("artifacts/model_arena/candidate_scorer_m7_v1")
M10_ROOT = Path("artifacts/model_arena/market_residual_m10_v1")
OUTPUT = Path("artifacts/model_arena/regime_router_m11_v1")
ARTIFACTS = ("m11_dynamic_model.joblib", "m11_static_model.joblib", "manifest.json",
             "m11_time_validation.json", "m11_time_validation.txt",
             "m11_time_validation_predictions.jsonl.gz", "m11_oof_training_predictions.jsonl.gz")


def kickoff(row):
    value = datetime.fromisoformat(row["kickoff"])
    if value.tzinfo is None:
        raise ValueError("Naive kickoff timestamp")
    return value.astimezone(timezone.utc)


def fold_partition(rows, start, end):
    if not start < end:
        raise ValueError("Invalid OOF prediction interval")
    fit_rows = [row for row in rows if kickoff(row) < start]
    predict_rows = [row for row in rows if start <= kickoff(row) < end]
    if {r["match_id"] for r in fit_rows} & {r["match_id"] for r in predict_rows}:
        raise CommandError("OOF fit/prediction match overlap")
    return fit_rows, predict_rows


def load_experts_verified(source, m7_root, m10_root):
    m7_model, m7_manifest = load_frozen_m7r(m7_root)
    m10_model, m10_manifest = load_frozen_m10r(m10_root)
    source_hash = sha256(source)
    if source_hash != m7_manifest.get("source_sha256") or source_hash != m10_manifest.get("source_sha256"):
        raise CommandError("M11 source hash differs from frozen expert manifests")
    if (m7_manifest.get("cutoff") != CUTOFF.isoformat()
            or m10_manifest.get("cutoff") != CUTOFF.isoformat()):
        raise CommandError("Frozen expert validation cutoff mismatch")
    return m7_model, m7_manifest, m10_model, m10_manifest, source_hash


def build_oof(rows):
    """Expanding temporal fits; no prediction match may enter that fold's fit."""
    folds, oof = [], []
    for index, day in enumerate(FOLD_START_DAYS, start=1):
        start = datetime(2026, 9, day, tzinfo=timezone.utc)
        end = datetime(2026, 9, day + 2, tzinfo=timezone.utc)
        fit_rows, predict_rows = fold_partition(rows, start, end)
        metadata = dict(fold=index, expert_train_from=min((kickoff(r) for r in fit_rows), default=None),
                        expert_train_until_exclusive=start.isoformat(),
                        predict_from=start.isoformat(), predict_until_exclusive=end.isoformat(),
                        expert_train_n=len(fit_rows), predict_n=len(predict_rows),
                        status="used", reason=None)
        metadata["expert_train_from"] = (metadata["expert_train_from"].isoformat()
                                         if metadata["expert_train_from"] else None)
        if len(fit_rows) < 500 or not predict_rows:
            metadata.update(status="skipped", reason="M7R fit has <500 rich candidates or prediction window empty")
            folds.append(metadata)
            continue
        x7 = np.asarray([rich_vector(row) for row in fit_rows], dtype=float)
        y7 = np.asarray([int(bool(row["hit"])) for row in fit_rows], dtype=int)
        if not np.all(np.isfinite(x7)) or len(np.unique(y7)) != 2:
            raise CommandError(f"Invalid M7R fold {index} fit matrix")
        temporary_m7 = fit_binary_model(x7, y7)
        temporary_m10 = fit_m10r(fit_rows)
        p7 = predict_m7r(temporary_m7, predict_rows)
        p10 = predict_m10r(temporary_m10, predict_rows)
        for row, m7, m10 in zip(predict_rows, p7, p10):
            record = dict(row)
            record.update(fold=index, m7r_probability=float(m7),
                          m10r_probability=float(m10))
            oof.append(record)
        metadata["m10_optimizer"] = temporary_m10.optimizer
        folds.append(metadata)
    oof.sort(key=lambda row: (kickoff(row), int(row["match_id"]), int(row["outcome"])))
    if not oof or len({(r["match_id"], r["outcome"]) for r in oof}) != len(oof):
        raise CommandError("Empty or duplicated OOF training rows")
    if any(kickoff(row) >= CUTOFF for row in oof):
        raise CommandError("OOF prediction after final validation cutoff")
    return oof, folds


def render(report):
    lines = ["MAGICSCORE M11 REGIME ROUTER v1", "", "OOF TRAIN",
             f"  candidates: {report['oof_train']['candidates']}",
             f"  matches: {report['oof_train']['matches']}",
             f"  folds used/skipped: {report['oof_train']['folds_used']}/{report['oof_train']['folds_skipped']}"]
    for fold in report["folds"]:
        lines.append(f"  fold_{fold['fold']}: {fold['status']} "
                     f"train={fold['expert_train_n']} predict={fold['predict_n']}"
                     + (f" reason={fold['reason']}" if fold['reason'] else ""))
    lines += ["", "VALIDATION",
              f"  candidates: {report['validation']['candidates']}",
              f"  matches: {report['validation']['matches']}", "", "OPTIMIZER"]
    for name in ("STATIC", "DYNAMIC"):
        item = report["optimizer"][name]
        lines.append(f"  {name}: success={item['success']} iterations={item['iterations']} "
                     f"objective={item['objective']:.6f}")
    lines += ["", "PROBABILITY QUALITY",
              "MODEL           N    HIT  MEAN_P     CAL      LL   BRIER     AUC"]
    for name in ("MARKET", "M7R", "M10R", "EQUAL_AVG", "M11_STATIC", "M11_DYNAMIC"):
        item = report["quality"][name]
        auc = f"{item['roc_auc']:.4f}" if item["roc_auc"] is not None else "n/a"
        lines.append(f"{name:<12} {item['n']:4} {item['actual_hit_rate']:6.4f} "
                     f"{item['mean_predicted_probability']:7.4f} "
                     f"{item['calibration_gap']:+7.4f} {item['logloss']:7.4f} "
                     f"{item['brier']:7.4f} {auc:>7}")
    lines += ["", "DELTA (M11_DYNAMIC minus baseline)"]
    for name in ("M10R", "M11_STATIC"):
        item = report["delta"][name]
        lines.append(f"  vs {name:<10} LL={item['logloss']:+.5f} "
                     f"Brier={item['brier']:+.5f} AUC={item['roc_auc']:+.5f}")
    lines.append(f"  primary criterion: {report['primary_success']}")
    lines.append(f"  routing value criterion: {report['routing_value_success']}")
    lines += ["", "ROUTER WEIGHTS",
              "EXPERT     MEAN MEDIAN    P10    P90 TOP_WEIGHT_SHARE"]
    for name in EXPERTS:
        item = report["weight_analysis"][name]
        lines.append(f"{name:<7} {item['mean']:7.4f} {item['median']:6.4f} "
                     f"{item['p10']:6.4f} {item['p90']:6.4f} "
                     f"{item['top_weight_share']:16.4f}")
    lines += ["", "REGIME BREAKDOWNS (descriptive only)",
              "GROUP                N  W_MARKET     W_M7R    W_M10R   M11_LL"]
    groups = (("OUTCOME", ("H", "D", "A")),
              ("ODDS", tuple(label for label, _, _ in ODDS_BINS)),
              ("EXPERT_DISAGREEMENT", tuple(label for label, _, _ in DISAGREEMENT_BINS)))
    for group, keys in groups:
        lines.append(group)
        for key in keys:
            item = report["regime_breakdowns"][group.lower()][key]
            if item["n"]:
                weights = item["mean_weights"]
                lines.append(f"  {key:<18} {item['n']:4} {weights['MARKET']:9.4f} "
                             f"{weights['M7R']:9.4f} {weights['M10R']:9.4f} "
                             f"{item['m11_logloss']:8.4f}")
            else:
                lines.append(f"  {key:<18}    0       n/a       n/a       n/a      n/a")
    lines += ["", "TOP-1 EV SELECTION (fixed thresholds; descriptive only)",
              "THR   M7R_N M7R_ACC M7R_ROI M10R_N M10R_ACC M10R_ROI M11_N M11_ACC M11_ROI M11_ODDS M11_P M11_EV M11_PROFIT"]
    def fmt(value):
        return f"{value:.4f}" if value is not None else "n/a"
    for threshold in THRESHOLDS:
        key = f"{threshold:.2f}"
        m7, m10, m11 = (report["selection"][name][key] for name in
                         ("M7R", "M10R", "M11_DYNAMIC"))
        lines.append(f"{key:>4} {m7['n']:6} {fmt(m7['hit_rate']):>7} {fmt(m7['roi']):>7} "
                     f"{m10['n']:6} {fmt(m10['hit_rate']):>8} {fmt(m10['roi']):>8} "
                     f"{m11['n']:5} {fmt(m11['hit_rate']):>7} {fmt(m11['roi']):>7} "
                     f"{fmt(m11['average_odds']):>8} {fmt(m11['mean_probability']):>5} "
                     f"{fmt(m11['mean_predicted_ev']):>6} {m11['profit_units']:10.2f}")
    lines += ["", "DAILY AVAILABILITY — Europe/Kyiv; M11_DYNAMIC",
              "DESCRIPTIVE ONLY — too few validation days for product conclusions",
              "THR  DAYS  >=1  >=3  >=5 >=10 MEDIAN MIN MAX"]
    for threshold in THRESHOLDS:
        key = f"{threshold:.2f}"
        item = report["daily_availability"][key]
        lines.append(f"{key:>4} {item['calendar_days_represented']:5} "
                     f"{item['days_with_at_least_1_pick']:4} "
                     f"{item['days_with_at_least_3_picks']:4} "
                     f"{item['days_with_at_least_5_picks']:4} "
                     f"{item['days_with_at_least_10_picks']:4} "
                     f"{item['median_picks_per_day']:6.1f} "
                     f"{item['min_picks_per_day']:3} {item['max_picks_per_day']:3}")
    lines += ["", "TOP STANDARDIZED ROUTER COEFFICIENTS"]
    for gate in ("M7R", "M10R"):
        lines.append(f"{gate} GATE")
        for item in report["top_coefficients"][gate]:
            lines.append(f"  {item['feature']:<36} {item['coefficient']:+.5f}")
    lines.append("")
    return "\n".join(lines)


def write_jsonl_gzip(path, rows, fields):
    with path.open("wb") as raw:
        with gzip.GzipFile(fileobj=raw, mode="wb", filename="", mtime=0) as compressed:
            for row in rows:
                payload = {field: row[field] for field in fields}
                compressed.write((json.dumps(payload, sort_keys=True,
                                             separators=(",", ":")) + "\n").encode())


class Command(BaseCommand):
    help = "Run M11 OOF-trained linear softmax regime router experiment."

    def add_arguments(self, parser):
        parser.add_argument("--source", default=str(SOURCE))
        parser.add_argument("--m7-root", default=str(M7_ROOT))
        parser.add_argument("--m10-root", default=str(M10_ROOT))
        parser.add_argument("--output-root", default=str(OUTPUT))

    def handle(self, *args, **options):
        source = Path(options["source"]).expanduser().resolve()
        m7_root = Path(options["m7_root"]).expanduser().resolve()
        m10_root = Path(options["m10_root"]).expanduser().resolve()
        root = Path(options["output_root"]).expanduser().resolve()
        if not source.is_file():
            raise CommandError(f"M11 source missing: {source}")
        if any((root / name).exists() for name in ARTIFACTS):
            raise CommandError(f"Refusing to overwrite M11 artifacts in {root}")
        m7_model, m7_manifest, m10_model, m10_manifest, source_hash = (
            load_experts_verified(source, m7_root, m10_root))
        rows = [row for row in load_close_rows(source) if row["rich_available"] is True]
        train, valid = time_split(rows, CUTOFF)
        if not all(row.get("hours_to_kickoff") is not None
                   and np.isfinite(float(row["hours_to_kickoff"])) for row in rows):
            raise CommandError("hours_to_kickoff unavailable or non-finite in rich source")
        oof, folds = build_oof(train)
        expert_train = expert_matrix(oof, [row["m7r_probability"] for row in oof],
                                     [row["m10r_probability"] for row in oof])
        y_train = np.asarray([int(bool(row["hit"])) for row in oof], dtype=float)
        static = fit_static(y_train, expert_train)
        dynamic = fit_dynamic(oof, y_train, expert_train, static)
        p7 = predict_m7r(m7_model, valid)
        p10 = predict_m10r(m10_model, valid)
        experts = expert_matrix(valid, p7, p10)
        p_static = static.predict(experts)
        p_dynamic, weights = dynamic.predict(valid, experts)
        p_equal = np.mean(experts, axis=1)
        if (not np.all(np.isfinite(p_dynamic)) or np.any((p_dynamic < 0) | (p_dynamic > 1))
                or not np.allclose(np.sum(weights, axis=1), 1, atol=1e-12)):
            raise CommandError("Invalid M11 final probability/weights")
        for row, a, b, c, d, e, w in zip(valid, p7, p10, p_equal, p_static, p_dynamic, weights):
            row.update(m7r_probability=float(a), m10r_probability=float(b),
                       equal_avg_probability=float(c), static_probability=float(d),
                       dynamic_probability=float(e), weight_market=float(w[0]),
                       weight_m7r=float(w[1]), weight_m10r=float(w[2]),
                       ev_m7r=float(a * row["odds"] - 1),
                       ev_m10r=float(b * row["odds"] - 1),
                       ev_m11=float(e * row["odds"] - 1),
                       expert_probability_range=float(np.ptp((row["market_probability"], a, b))))
        if {row["match_id"] for row in oof} & {row["match_id"] for row in valid}:
            raise CommandError("OOF/validation match overlap")
        quality = {name: probability_metrics(valid, values) for name, values in (
            ("MARKET", experts[:, 0]), ("M7R", p7), ("M10R", p10),
            ("EQUAL_AVG", p_equal), ("M11_STATIC", p_static), ("M11_DYNAMIC", p_dynamic))}
        delta = {name: {metric: quality["M11_DYNAMIC"][metric] - quality[name][metric]
                        for metric in ("logloss", "brier", "roc_auc")}
                 for name in ("M10R", "M11_STATIC")}
        probability_keys = (("M7R", "m7r_probability"), ("M10R", "m10r_probability"),
                            ("M11_DYNAMIC", "dynamic_probability"))
        selection = {name: selection_summaries(top_one(valid, key), key, valid)
                     for name, key in probability_keys}
        daily = {f"{threshold:.2f}": daily_availability(valid,
                 [row for row in top_one(valid, "dynamic_probability")
                  if row["ev_m11"] >= threshold]) for threshold in THRESHOLDS}
        coefficients = {}
        for gate, beta in (("M7R", dynamic.beta_m7), ("M10R", dynamic.beta_m10)):
            coefficients[gate] = sorted((dict(feature=name, coefficient=float(value))
                                         for name, value in zip(FEATURE_NAMES, beta)),
                                        key=lambda item: (-abs(item["coefficient"]), item["feature"]))[:12]
        report = dict(experiment="regime_router_m11_v1", oof_train=dict(
                          candidates=len(oof), matches=len({row["match_id"] for row in oof}),
                          folds_used=sum(f["status"] == "used" for f in folds),
                          folds_skipped=sum(f["status"] == "skipped" for f in folds)),
                      folds=folds, validation=dict(candidates=len(valid),
                          matches=len({row["match_id"] for row in valid}), cutoff=CUTOFF.isoformat()),
                      optimizer=dict(STATIC=static.optimizer, DYNAMIC=dynamic.optimizer),
                      quality=quality, delta=delta,
                      primary_success=(delta["M10R"]["logloss"] < 0 and delta["M10R"]["brier"] < 0),
                      routing_value_success=(delta["M11_STATIC"]["logloss"] < 0
                                             and delta["M11_STATIC"]["brier"] < 0),
                      weight_analysis=weight_analysis(valid),
                      regime_breakdowns=regime_breakdowns(valid), selection=selection,
                      daily_availability=daily, top_coefficients=coefficients,
                      limitation="Retrospective six-day validation; selections and regimes descriptive only. No threshold tuning or abstention model.")
        root.mkdir(parents=True, exist_ok=True)
        joblib.dump(dynamic, root / ARTIFACTS[0])
        joblib.dump(static, root / ARTIFACTS[1])
        manifest = dict(experiment="regime_router_m11_v1", source=str(source),
                        source_sha256=source_hash,
                        m7r_model_path=str(m7_root / "m7r_model.joblib"),
                        m7r_model_sha256=m7_manifest["m7r_sha256"],
                        m10r_model_path=str(m10_root / "m10r_model.joblib"),
                        m10r_model_sha256=m10_manifest["m10r_model_sha256"],
                        m11_dynamic_model_sha256=sha256(root / ARTIFACTS[0]),
                        m11_static_model_sha256=sha256(root / ARTIFACTS[1]),
                        feature_names=list(FEATURE_NAMES), oof_folds=folds,
                        validation_cutoff=CUTOFF.isoformat(),
                        formulation="linear_softmax_mixture_of_experts",
                        reference_expert="MARKET", l2_lambda=L2_LAMBDA,
                        static_penalty="0.5 * lambda * sum(two scalar logits^2)",
                        dynamic_penalty="0.5 * lambda * sum(beta_7^2 + beta_10^2); intercepts unpenalized",
                        probability_eps=EPS, optimizer=report["optimizer"],
                        random_split=False, hyperparameter_search=False,
                        threshold_search=False, uses_market_data=True,
                        snapshot_feature="hours_to_kickoff present and finite on all rich source rows")
        (root / ARTIFACTS[2]).write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
        (root / ARTIFACTS[3]).write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
        text_report = render(report)
        (root / ARTIFACTS[4]).write_text(text_report)
        validation_fields = ("match_id", "kickoff", "outcome", "outcome_key", "hit", "odds",
                             "market_probability", "m7r_probability", "m10r_probability",
                             "equal_avg_probability", "static_probability", "dynamic_probability",
                             "weight_market", "weight_m7r", "weight_m10r", "ev_m7r", "ev_m10r", "ev_m11")
        write_jsonl_gzip(root / ARTIFACTS[5], valid, validation_fields)
        oof_fields = ("fold", "match_id", "kickoff", "outcome", "hit", "market_probability",
                      "oof_m7r_probability", "oof_m10r_probability")
        oof_ledger = [{**row, "oof_m7r_probability": row["m7r_probability"],
                       "oof_m10r_probability": row["m10r_probability"]} for row in oof]
        write_jsonl_gzip(root / ARTIFACTS[6], oof_ledger, oof_fields)
        self.stdout.write(text_report)
