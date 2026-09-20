"""M12 v1: fixed retrospective daily reliability/availability policies."""

import gzip
import json
from datetime import datetime, timezone
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from predictions.management.commands.run_magicscore_candidate_scorer_m7 import load_close_rows
from predictions.services.model_arena.candidate_scorer_m7 import (
    load_frozen_m7r, predict_m7r, sha256,
)
from predictions.services.model_arena.daily_selector_m12 import (
    K_VALUES, PROBABILITY_FLOORS, SELECTORS, TIMEZONE, UNIVERSES, WEEKDAYS,
    choose_decisions, daily_records, in_universe, local_date, rank_by_day,
    raw_weekday_inventory, select_policy, summarize_policy,
)
from predictions.services.model_arena.m10r_shadow import load_frozen_m10r, predict_m10r


CUTOFF = datetime(2026, 9, 15, tzinfo=timezone.utc)
SOURCE = Path("artifacts/model_arena/candidate_outcome_v2_backtest/candidate_outcome_v2_backtest.jsonl.gz")
M7_ROOT = Path("artifacts/model_arena/candidate_scorer_m7_v1")
M10_ROOT = Path("artifacts/model_arena/market_residual_m10_v1")
OUTPUT = Path("artifacts/model_arena/daily_selector_m12_v1")
ARTIFACTS = ("manifest.json", "m12_daily_reliability.txt", "m12_daily_reliability.json",
             "m12_validation_selections.jsonl.gz", "m12_daily_summary.jsonl.gz")
WARNING = "RETROSPECTIVE DEVELOPMENT / DESCRIPTIVE ONLY / NOT FRESH VALIDATION"


def kickoff(row):
    value = datetime.fromisoformat(row["kickoff"])
    if value.tzinfo is None:
        raise ValueError("Naive kickoff")
    return value.astimezone(timezone.utc)


def validation_rich_rows(close_rows):
    train_ids = {int(row["match_id"]) for row in close_rows if kickoff(row) < CUTOFF}
    valid = [row for row in close_rows if kickoff(row) >= CUTOFF
             and row["rich_available"] is True]
    if train_ids & {int(row["match_id"]) for row in valid}:
        raise CommandError("Validation match also appears before cutoff")
    if not valid:
        raise CommandError("No rich validation candidates")
    return valid


def load_verified_experts(source, m7_root, m10_root):
    m7_model, m7_manifest = load_frozen_m7r(m7_root)
    m10_model, m10_manifest = load_frozen_m10r(m10_root)
    source_hash = sha256(source)
    if source_hash != m7_manifest.get("source_sha256") or source_hash != m10_manifest.get("source_sha256"):
        raise CommandError("M12 source hash differs from frozen expert manifests")
    if m7_manifest.get("cutoff") != CUTOFF.isoformat() or m10_manifest.get("cutoff") != CUTOFF.isoformat():
        raise CommandError("Frozen expert cutoff mismatch")
    return m7_model, m7_manifest, m10_model, m10_manifest, source_hash


def write_jsonl_gzip(path, rows):
    with path.open("wb") as raw:
        with gzip.GzipFile(fileobj=raw, mode="wb", filename="", mtime=0) as compressed:
            for row in rows:
                compressed.write((json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n").encode())


def render(report):
    def fmt(value, digits=4):
        return f"{value:.{digits}f}" if value is not None else "n/a"

    lines = ["MAGICSCORE M12 DAILY RELIABILITY SELECTOR v1", "",
             "WARNING", WARNING,
             "Results are descriptive; no K, probability floor or universe was optimized.", "",
             "VALIDATION", f"  rich candidates: {report['validation']['rich_candidates']}",
             f"  rich matches: {report['validation']['rich_matches']}",
             f"  local calendar days: {report['validation']['local_calendar_days']}", ""]
    for universe in UNIVERSES:
        info = report["universes"][universe]
        lines += [f"{universe} UNIVERSE {info['odds_range']}",
                  f"  candidates: {info['candidates']}  matches: {info['matches']}  "
                  f"days: {info['calendar_days']}", "",
                  "DAILY TOP-K RELIABILITY",
                  "MODEL     K    N DAYS FULL    ACC  MEAN_P     CAL   ODDS     ROI"]
        for selector in SELECTORS:
            for k in K_VALUES:
                item = report["top_k"][universe][selector][f"TOP{k}"]
                lines.append(f"{selector:<7} {k:2} {item['selections_n']:4} "
                             f"{item['calendar_days']:4} {item['days_reaching_full_k']:4} "
                             f"{fmt(item['hit_rate']):>6} {fmt(item['mean_predicted_probability']):>7} "
                             f"{fmt(item['calibration_gap']):>7} {fmt(item['average_odds'], 3):>6} "
                             f"{fmt(item['roi']):>7}")
        lines.append("")
    lines += ["M10R QUALITY-VOLUME CURVE — PRIMARY",
              "K      N     ACC   MEAN_P  CAL_GAP AVG_ODDS DAYS_FULL MED/DAY MIN/DAY WEAKEST_P_MED"]
    for k in K_VALUES:
        item = report["top_k"]["PRIMARY"]["M10R"][f"TOP{k}"]
        lines.append(f"{k:2} {item['selections_n']:6} {fmt(item['hit_rate']):>7} "
                     f"{fmt(item['mean_predicted_probability']):>8} "
                     f"{fmt(item['calibration_gap']):>8} "
                     f"{fmt(item['average_odds'], 3):>8} "
                     f"{item['days_reaching_full_k']:9} "
                     f"{fmt(item['median_selections_per_day'], 1):>7} "
                     f"{item['min_selections_per_day']:7} "
                     f"{fmt(item['median_daily_floor_probability']):>13}")
    lines += ["", "M10R DAILY WORST-PICK PROBABILITY — PRIMARY",
              "K       MEAN    MEDIAN      MIN      MAX"]
    for k in K_VALUES:
        item = report["top_k"]["PRIMARY"]["M10R"][f"TOP{k}"]
        lines.append(f"{k:2} {fmt(item['mean_daily_floor_probability']):>9} "
                     f"{fmt(item['median_daily_floor_probability']):>9} "
                     f"{fmt(item['min_daily_floor_probability']):>8} "
                     f"{fmt(item['max_daily_floor_probability']):>8}")
    lines += ["", "M10R FIXED PROBABILITY FLOORS — PRIMARY",
              "P_MIN    N    ACC  MEAN_P     CAL   ODDS     ROI D>=1 D>=3 D>=5 D>=10 MED/DAY MIN MAX"]
    for floor in PROBABILITY_FLOORS:
        item = report["probability_floors"][f"P{round(floor * 100)}"]
        lines.append(f"{floor:.2f} {item['selections_n']:4} {fmt(item['hit_rate']):>6} "
                     f"{fmt(item['mean_predicted_probability']):>7} "
                     f"{fmt(item['calibration_gap']):>7} "
                     f"{fmt(item['average_odds'], 3):>6} {fmt(item['roi']):>7} "
                     f"{item['days_with_at_least_1']:4} {item['days_with_at_least_3']:4} "
                     f"{item['days_with_at_least_5']:4} {item['days_with_at_least_10']:5} "
                     f"{fmt(item['median_selections_per_day'], 1):>7} "
                     f"{item['min_selections_per_day']:3} {item['max_selections_per_day']:3}")
    lines += ["", "PRIMARY vs SHADOW — M10R COVERAGE COST",
              "K   DELTA_N DELTA_DAYS_FULL DELTA_ACC DELTA_ODDS DELTA_WEAKEST_P_MED"]
    for k in (3, 5, 10):
        item = report["primary_vs_shadow"][f"TOP{k}"]
        lines.append(f"{k:2} {item['delta_selections_n']:+8d} "
                     f"{item['delta_days_reaching_full_k']:+15d} "
                     f"{item['delta_hit_rate']:+9.4f} "
                     f"{item['delta_average_odds']:+10.4f} "
                     f"{item['delta_median_daily_floor_probability']:+18.4f}")
    lines += ["", "DAILY DETAIL — PRIMARY M10R",
              "DATE       AVAILABLE TOP3_N TOP3_ACC TOP5_N TOP5_ACC TOP10_N TOP10_ACC"]
    for day in report["daily_detail"]:
        info = report["daily_detail"][day]
        lines.append(f"{day} {info['available_primary']:9} "
                     f"{info['TOP3']['n']:6} {fmt(info['TOP3']['accuracy']):>8} "
                     f"{info['TOP5']['n']:6} {fmt(info['TOP5']['accuracy']):>8} "
                     f"{info['TOP10']['n']:7} {fmt(info['TOP10']['accuracy']):>9}")
    lines += ["", "WEEKDAY RAW AVAILABILITY — ALL RETROSPECTIVE CLOSE ROWS",
              "Pre-cutoff M10 probabilities are in-sample; inventory uses no M10 scores.",
              "WEEKDAY     CANDIDATE_MATCHES RICH_MATCHES PRIMARY_RAW_RICH_MATCHES"]
    for day in WEEKDAYS:
        item = report["raw_weekday_availability"][day]
        lines.append(f"{day:<10} {item['candidate_matches']:17} "
                     f"{item['rich_matches']:12} {item['primary_raw_rich_matches']:24}")
    lines += ["", "DAILY METRICS",
              "Six local days only. Daily accuracy statistics use days with picks; "
              "pick-count quantiles include zero-pick days.", ""]
    return "\n".join(lines)


class Command(BaseCommand):
    help = "Report fixed retrospective M12 daily reliability/availability policies."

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
            raise CommandError(f"M12 source missing: {source}")
        if any((root / name).exists() for name in ARTIFACTS):
            raise CommandError(f"Refusing to overwrite M12 artifacts in {root}")
        m7, manifest7, m10, manifest10, source_hash = (
            load_verified_experts(source, m7_root, m10_root))
        close_rows = load_close_rows(source)
        validation_rows = validation_rich_rows(close_rows)
        p7, p10 = predict_m7r(m7, validation_rows), predict_m10r(m10, validation_rows)
        for row, prob7, prob10 in zip(validation_rows, p7, p10):
            row["m7r_probability"] = float(prob7)
            row["m10r_probability"] = float(prob10)
        top_k, floors, universe_info = {}, {}, {}
        selection_ledger, daily_ledger, daily_detail = [], [], {}
        for universe in UNIVERSES:
            eligible = [row for row in validation_rows if in_universe(row, universe)]
            top_k[universe] = {}
            universe_info[universe] = dict(
                odds_range="1.40 <= odds < 2.50" if universe == "PRIMARY" else "1.40 <= odds <= 3.00",
                candidates=len(eligible), matches=len({row["match_id"] for row in eligible}),
                calendar_days=len({local_date(row["kickoff"]) for row in eligible}))
            for selector in SELECTORS:
                decisions = choose_decisions(validation_rows, universe, selector)
                ranked = rank_by_day(decisions)
                top_k[universe][selector] = {}
                for k in K_VALUES:
                    policy = f"TOP{k}"
                    selected = select_policy(ranked, k=k)
                    summary = summarize_policy(ranked, selected, k=k)
                    top_k[universe][selector][policy] = summary
                    daily_ledger.extend(daily_records(ranked, selected, universe, selector, policy))
                    selection_ledger.extend((row, universe, selector, policy)
                                            for day in sorted(selected) for row in selected[day])
                    if universe == "PRIMARY" and selector == "M10R" and k in (3, 5, 10):
                        for day in sorted(ranked):
                            daily_detail.setdefault(day, {"available_primary": len(ranked[day])})[policy] = dict(
                                n=len(selected[day]), accuracy=float(sum(bool(r["hit"]) for r in selected[day])
                                    / len(selected[day])) if selected[day] else None)
                if universe == "PRIMARY" and selector == "M10R":
                    for floor in PROBABILITY_FLOORS:
                        policy = f"P{round(floor * 100)}"
                        selected = select_policy(ranked, floor=floor)
                        floors[policy] = summarize_policy(ranked, selected)
                        daily_ledger.extend(daily_records(ranked, selected, universe, selector, policy))
                        selection_ledger.extend((row, universe, selector, policy)
                                                for day in sorted(selected) for row in selected[day])
        cost = {}
        for k in (3, 5, 10):
            policy = f"TOP{k}"
            primary = top_k["PRIMARY"]["M10R"][policy]
            shadow = top_k["SHADOW"]["M10R"][policy]
            cost[policy] = dict(
                delta_selections_n=shadow["selections_n"] - primary["selections_n"],
                delta_days_reaching_full_k=shadow["days_reaching_full_k"] - primary["days_reaching_full_k"],
                delta_hit_rate=shadow["hit_rate"] - primary["hit_rate"],
                delta_average_odds=shadow["average_odds"] - primary["average_odds"],
                delta_median_daily_floor_probability=(shadow["median_daily_floor_probability"]
                                                       - primary["median_daily_floor_probability"]),
            )
        report = dict(experiment="daily_selector_m12_v1", warning=WARNING,
                      validation=dict(rich_candidates=len(validation_rows),
                                      rich_matches=len({row["match_id"] for row in validation_rows}),
                                      local_calendar_days=len({local_date(row["kickoff"]) for row in validation_rows})),
                      universes=universe_info, top_k=top_k, probability_floors=floors,
                      primary_vs_shadow=cost, daily_detail=daily_detail,
                      raw_weekday_availability=raw_weekday_inventory(close_rows),
                      weekday_inventory_note="Raw availability only; no M10 scoring before cutoff because frozen M10 is in-sample there.",
                      daily_metric_note="Daily accuracy uses days with picks; pick count quantiles include zero-pick days. Six-day sample is descriptive only.")
        manifest = dict(experiment="daily_selector_m12_v1", source=str(source),
                        source_sha256=source_hash,
                        m7r_model_path=str(m7_root / "m7r_model.joblib"),
                        m7r_model_sha256=manifest7["m7r_sha256"],
                        m10r_model_path=str(m10_root / "m10r_model.joblib"),
                        m10r_model_sha256=manifest10["m10r_model_sha256"],
                        validation_cutoff=CUTOFF.isoformat(), timezone=TIMEZONE,
                        universes={"PRIMARY": "1.40 <= odds < 2.50", "SHADOW": "1.40 <= odds <= 3.00"},
                        daily_k=list(K_VALUES), probability_floors=list(PROBABILITY_FLOORS),
                        selection="highest_probability_per_match",
                        market_tie_break="lower odds, then H/D/A",
                        m7r_m10r_tie_break="higher predicted EV, then H/D/A",
                        daily_tie_break="higher predicted EV, then match_id, then H/D/A",
                        random_split=False, model_training=False,
                        threshold_optimization=False, roi_optimization=False,
                        warning="heavily explored retrospective development period; results are descriptive only")
        selection_fields = ("universe", "selector", "policy", "local_date", "local_weekday",
                            "rank_in_day", "match_id", "kickoff", "outcome", "outcome_key", "hit",
                            "odds", "market_probability", "m7r_probability", "m10r_probability",
                            "predicted_ev")
        selections = [{**{name: row[name] for name in selection_fields if name in row},
                       "universe": universe, "selector": selector, "policy": policy}
                      for row, universe, selector, policy in selection_ledger]
        root.mkdir(parents=True, exist_ok=True)
        (root / ARTIFACTS[0]).write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
        text_report = render(report)
        (root / ARTIFACTS[1]).write_text(text_report)
        (root / ARTIFACTS[2]).write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
        write_jsonl_gzip(root / ARTIFACTS[3], selections)
        write_jsonl_gzip(root / ARTIFACTS[4], daily_ledger)
        self.stdout.write(text_report)
