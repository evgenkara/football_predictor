"""Descriptive prospective M10R scoring and fixed product shadow rules."""

import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from predictions.services.model_arena.m10r_shadow import (
    CHECKPOINTS, M7_RULES, RULES, daily_availability,
    load_frozen_m10r, load_prospective_freeze, select_top_one,
)
from predictions.services.model_arena.market_residual_m10 import probability_metrics


def read_unique(path, freeze_hash=None):
    rows = {}
    if not path.exists():
        return rows
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            if not line.strip():
                continue
            row = json.loads(line)
            key = (int(row["match_id"]), int(row["outcome"]))
            if key in rows:
                raise CommandError(f"Duplicate ledger key in {path}: {key}")
            if freeze_hash is not None and row.get("m10_freeze_sha256") != freeze_hash:
                raise CommandError("M10R shadow row freeze hash mismatch")
            rows[key] = row
    return rows


def product_summary(picks, settlements):
    settled = [(row, settlements[(int(row["match_id"]), int(row["outcome"]))])
               for row in picks if (int(row["match_id"]), int(row["outcome"])) in settlements]
    n = len(settled)
    profit = sum(float(result["profit_units"]) for _, result in settled)
    return dict(total=len(picks), settled=n, pending=len(picks) - n,
                hit_rate=sum(int(bool(result["hit"])) for _, result in settled) / n if n else None,
                average_odds=sum(float(row["odds"]) for row, _ in settled) / n if n else None,
                profit_units=profit, roi=profit / n if n else None)


class Command(BaseCommand):
    help = "Report M10R prospective probability quality and parallel fixed shadow rules."

    def add_arguments(self, parser):
        parser.add_argument("--m10-root", default="artifacts/model_arena/market_residual_m10_v1")
        parser.add_argument("--candidate-root", default="artifacts/model_arena/candidate_outcome_v2")

    def handle(self, *args, **options):
        root = Path(options["m10_root"]).expanduser().resolve()
        candidate_root = Path(options["candidate_root"]).expanduser().resolve()
        freeze, freeze_hash = load_prospective_freeze(root, candidate_root)
        load_frozen_m10r(root, freeze["manifest"]["sha256"])
        shadows = read_unique(root / "prospective_shadow.jsonl", freeze_hash)
        settlements = read_unique(candidate_root / "settlements.jsonl")
        for row in shadows.values():
            if row.get("candidate_freeze_sha256") != freeze["candidate_outcome_v2"]["freeze_sha256"]:
                raise CommandError("Shadow candidate freeze hash mismatch")
        for row in settlements.values():
            if row.get("freeze_sha256") != freeze["candidate_outcome_v2"]["freeze_sha256"]:
                raise CommandError("Settlement Candidate v2 freeze hash mismatch")
        shadow_rows = sorted(shadows.values(), key=lambda row: (
            row["kickoff"], int(row["match_id"]), int(row["outcome"])))
        settled = []
        for key, row in shadows.items():
            result = settlements.get(key)
            if result is not None:
                settled.append({**row, "hit": bool(result["hit"])})
        settled.sort(key=lambda row: (row["kickoff"], int(row["match_id"]), int(row["outcome"])))
        self.stdout.write("MAGICSCORE M10R PROSPECTIVE SHADOW")
        self.stdout.write(f"Freeze: {freeze['frozen_at']} ({freeze_hash})")
        self.stdout.write(f"Rich candidates: {len(shadow_rows)}  settled: {len(settled)}  "
                          f"pending: {len(shadow_rows) - len(settled)}")
        reached = [point for point in CHECKPOINTS if len(settled) >= point]
        next_point = next((point for point in CHECKPOINTS if len(settled) < point), None)
        self.stdout.write(f"Checkpoints reached: {reached or 'none'}; next: {next_point or 'complete'}")
        self.stdout.write("PROBABILITY QUALITY — ALL SETTLED RICH CANDIDATES")
        self.stdout.write("MODEL       N    HIT  MEAN_P     CAL      LL   BRIER     AUC")
        models = (("MARKET", "market_probability"), ("RICH_AVG", "rich_avg_probability"),
                  ("ALL5_AVG", "all5_avg_probability"), ("M7R", "m7r_probability"),
                  ("M10R", "m10r_probability"))
        quality = {}
        for name, key in models:
            if settled:
                item = probability_metrics(settled, [row[key] for row in settled])
                quality[name] = item
                auc = f"{item['roc_auc']:.4f}" if item["roc_auc"] is not None else "n/a"
                self.stdout.write(f"{name:<9} {item['n']:4} {item['actual_hit_rate']:6.4f} "
                                  f"{item['mean_predicted_probability']:7.4f} "
                                  f"{item['calibration_gap']:+7.4f} "
                                  f"{item['logloss']:7.4f} {item['brier']:7.4f} {auc:>7}")
            else:
                self.stdout.write(f"{name:<9}    0    n/a      n/a     n/a     n/a     n/a     n/a")
        if len(settled) < CHECKPOINTS[0]:
            self.stdout.write("PROSPECTIVE CRITERIA: pending first 50 settled rich candidates; no conclusion")
        else:
            for baseline in ("MARKET", "M7R"):
                ll = quality["M10R"]["logloss"] < quality[baseline]["logloss"]
                br = quality["M10R"]["brier"] < quality[baseline]["brier"]
                self.stdout.write(f"M10R vs {baseline}: LogLoss better={ll}; Brier better={br}")
        self.stdout.write("PRODUCT SHADOW — ONE TOP-EV CANDIDATE PER MATCH")
        self.stdout.write("RULE          TOTAL SETTLED PENDING    HIT    ODDS   PROFIT     ROI")
        for name, probability_key, threshold in (
            *((key, "m7r_probability", value) for key, value in M7_RULES.items()),
            *((key, "m10r_probability", value) for key, value in RULES.items()),
        ):
            picks = select_top_one(shadow_rows, probability_key, threshold)
            item = product_summary(picks, settlements)
            fmt = lambda value: f"{value:.4f}" if value is not None else "n/a"
            self.stdout.write(f"{name:<12} {item['total']:5} {item['settled']:7} "
                              f"{item['pending']:7} {fmt(item['hit_rate']):>6} "
                              f"{fmt(item['average_odds']):>7} "
                              f"{item['profit_units']:+8.2f} {fmt(item['roi']):>7}")
        self.stdout.write("DAILY AVAILABILITY — Europe/Kyiv, descriptive only")
        self.stdout.write("RULE          DAYS  >=1  >=3  >=5 >=10 MEDIAN MIN MAX")
        for name, threshold in RULES.items():
            picks = select_top_one(shadow_rows, "m10r_probability", threshold)
            item = daily_availability(shadow_rows, picks)
            median = f"{item['median_picks_per_day']:.1f}" if item["median_picks_per_day"] is not None else "n/a"
            minimum = str(item["min_picks_per_day"]) if item["min_picks_per_day"] is not None else "n/a"
            maximum = str(item["max_picks_per_day"]) if item["max_picks_per_day"] is not None else "n/a"
            self.stdout.write(f"{name:<12} {item['calendar_days_represented']:4} "
                              f"{item['days_with_at_least_1_pick']:4} "
                              f"{item['days_with_at_least_3_picks']:4} "
                              f"{item['days_with_at_least_5_picks']:4} "
                              f"{item['days_with_at_least_10_picks']:4} "
                              f"{median:>6} {minimum:>3} {maximum:>3}")
