"""Report frozen M12 prospective policies without drawing early conclusions."""

from datetime import datetime
from pathlib import Path
from statistics import mean
from zoneinfo import ZoneInfo

from django.core.management.base import BaseCommand

from predictions.services.model_arena.daily_selector_m12 import WEEKDAYS
from predictions.services.model_arena.m12_shadow import (
    DAYS, LIVE, POLICIES, SELECTIONS, join_settlements, load_freeze,
    policy_summary, read_jsonl, validate_ledgers,
)


def fmt(value, decimals=3):
    return "n/a" if value is None else f"{value:.{decimals}f}"


class Command(BaseCommand):
    help = "Report settled/pending M12 daily reliability policies and availability."

    def add_arguments(self, parser):
        parser.add_argument("--m12-root", default="artifacts/model_arena/daily_selector_m12_v1")
        parser.add_argument("--m10-root", default="artifacts/model_arena/market_residual_m10_v1")
        parser.add_argument("--candidate-root", default="artifacts/model_arena/candidate_outcome_v2")

    def handle(self, *args, **options):
        root = Path(options["m12_root"]).expanduser().resolve()
        m10 = Path(options["m10_root"]).expanduser().resolve()
        candidate = Path(options["candidate_root"]).expanduser().resolve()
        freeze, digest = load_freeze(root, m10, candidate)
        today = datetime.now(ZoneInfo("Europe/Kyiv")).date().isoformat()
        days = read_jsonl(root / DAYS)
        selections = read_jsonl(root / SELECTIONS)
        validate_ledgers(days, selections, digest, today)
        days.sort(key=lambda row: row["local_date"])
        joined = join_settlements(selections, read_jsonl(candidate / "settlements.jsonl"),
                                  freeze["candidate_outcome_v2"]["freeze_sha256"])
        live_path = root / LIVE
        if live_path.exists():
            import json
            live = json.loads(live_path.read_text())
            if live.get("m12_freeze_sha256") != digest or live.get("status") != "LIVE / NOT FINALIZED":
                raise ValueError("M12 live status freeze/status mismatch")
            live_date = live["local_date"]
        else:
            live_date = today
        out = self.stdout.write
        out("MAGICSCORE M12 PROSPECTIVE DAILY RELIABILITY")
        out(f"Freeze: {freeze['frozen_at']} ({digest})")
        out("Prospective only. No policy winner before sufficient settled sample.")
        out(f"DAYS: finalized={len(days)} current live date={live_date}")
        out("POLICY SUMMARY")
        out("POLICY       PICKS SETTLED PENDING    ACC MEAN_P    CAL   ODDS  PROFIT    ROI")
        summaries = {}
        for policy in POLICIES:
            item = policy_summary(policy, days, joined)
            summaries[policy] = item
            out(f"{policy:<12} {item['picks']:5} {item['settled']:7} {item['pending']:7} "
                f"{fmt(item['accuracy']):>6} {fmt(item['mean_probability']):>6} "
                f"{fmt(item['calibration_gap']):>6} {fmt(item['average_odds']):>6} "
                f"{item['profit_units']:+7.2f} {fmt(item['roi']):>6}")
        out("DAILY AVAILABILITY — Europe/Kyiv; descriptive only")
        out("POLICY        DAYS >=1 >=3 >=5 >=10 MED MIN MAX FULL_K")
        for policy, item in summaries.items():
            full = item["days_reaching_full_k"]
            out(f"{policy:<12} {item['finalized_days']:4} {item['days_with_at_least_1']:3} "
                f"{item['days_with_at_least_3']:3} {item['days_with_at_least_5']:3} "
                f"{item['days_with_at_least_10']:4} {fmt(item['median_picks_per_day'],1):>3} "
                f"{fmt(item['min_picks_per_day'],0):>3} {fmt(item['max_picks_per_day'],0):>3} "
                f"{str(full) if full is not None else 'n/a':>6}")
        out("DAILY RELIABILITY — days with settled selections only")
        out("POLICY       DAYS MEAN MEDIAN MIN MAX  >=60 >=70 >=80 >=90 ==100")
        for policy, item in summaries.items():
            a = item["accuracy_days"]
            out(f"{policy:<12} {item['settled_days']:4} {fmt(item['mean_daily_accuracy']):>4} "
                f"{fmt(item['median_daily_accuracy']):>6} {fmt(item['min_daily_accuracy']):>4} "
                f"{fmt(item['max_daily_accuracy']):>4} {a['60']:5} {a['70']:4} {a['80']:4} "
                f"{a['90']:4} {a['100']:5}")
        out("WORST PICK QUALITY — finalized TOP-K days with picks")
        out("POLICY        MEAN MEDIAN MIN MAX")
        for policy in POLICIES[:5]:
            item = summaries[policy]
            out(f"{policy:<12} {fmt(item['weakest_mean']):>4} {fmt(item['weakest_median']):>6} "
                f"{fmt(item['weakest_min']):>4} {fmt(item['weakest_max']):>4}")
        out("CHECKPOINTS — selections and settled picks; quality conclusions withheld below 50 settled")
        for policy, item in summaries.items():
            out(f"{policy:<12} selected {item['selection_checkpoint']['progress']}; "
                f"settled {item['checkpoint']['progress']}: {item['checkpoint']['status']}")
        out("RAW DAILY INVENTORY")
        out("DATE         PRIMARY  TOP1 TOP3 TOP5 TOP10 TOP20  P50 P55 P60 P65 P70")
        for day in days:
            c = day["policy_counts"]
            out(f"{day['local_date']} {day['available_match_decisions']:7} "
                + " ".join(f"{c[policy]:5}" for policy in POLICIES))
        out("WEEKDAY PROSPECTIVE SUMMARY — descriptive only")
        out("WEEKDAY    DAYS PRIMARY TOP5 TOP10 P60 P65")
        for weekday in WEEKDAYS:
            subset = [day for day in days if day["local_weekday"] == weekday]
            def avg(key):
                return mean(day["available_match_decisions"] if key == "PRIMARY"
                            else day["policy_counts"][key] for day in subset) if subset else None
            out(f"{weekday:<10} {len(subset):4} {fmt(avg('PRIMARY'),1):>7} "
                f"{fmt(avg('M12_TOP5'),1):>4} {fmt(avg('M12_TOP10'),1):>5} "
                f"{fmt(avg('M12_P60'),1):>4} {fmt(avg('M12_P65'),1):>4}")
