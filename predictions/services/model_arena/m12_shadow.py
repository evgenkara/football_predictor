"""Prospective, append-only daily M12 policies over frozen M10R shadow scores."""

import json
import math
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from statistics import mean, median
from zoneinfo import ZoneInfo

from django.core.management.base import CommandError

from .candidate_scorer_m7 import sha256
from .daily_selector_m12 import (
    K_VALUES, PROBABILITY_FLOORS, TIMEZONE, WEEKDAYS, choose_decisions,
    local_date, rank_by_day,
)
from .m10r_shadow import aware_time, load_prospective_freeze


EXPERIMENT = "m12_daily_reliability_prospective_shadow_v1"
CHECKPOINTS = (50, 100, 250, 500, 1000)
POLICIES = tuple([f"M12_TOP{k}" for k in K_VALUES]
                 + [f"M12_P{int(p * 100)}" for p in PROBABILITY_FLOORS])
SELECTIONS = "prospective_daily_selections.jsonl"
DAYS = "prospective_finalized_days.jsonl"
LIVE = "current_day_status.json"


def read_jsonl(path):
    path = Path(path)
    if not path.exists():
        return []
    with path.open(encoding="utf-8") as stream:
        return [json.loads(line) for line in stream if line.strip()]


def append_jsonl(path, rows):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as stream:
        for row in rows:
            stream.write(json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n")


def load_freeze(root, m10_root, candidate_root):
    root, m10_root, candidate_root = map(Path, (root, m10_root, candidate_root))
    path, sidecar = root / "prospective_policy_freeze.json", root / "prospective_policy_freeze.sha256"
    if not path.is_file() or not sidecar.is_file():
        raise CommandError("M12 prospective freeze missing")
    digest = sha256(path)
    if sidecar.read_text().split()[0] != digest:
        raise CommandError("M12 prospective freeze hash mismatch")
    freeze = json.loads(path.read_text())
    expected = {f"M12_TOP{k}": {"kind": "daily_top_k", "k": k, "checkpoints": list(CHECKPOINTS)}
                for k in K_VALUES}
    expected.update({f"M12_P{int(p * 100)}": {"kind": "probability_floor",
                     "min_probability": p, "checkpoints": list(CHECKPOINTS)} for p in PROBABILITY_FLOORS})
    if (freeze.get("experiment") != "m12_daily_reliability_policy_freeze_v1"
            or freeze.get("policies") != expected
            or freeze.get("primary_universe") != {"market": "1X2", "odds_min_inclusive": 1.4,
                                                      "odds_max_exclusive": 2.5}
            or freeze.get("timezone") != TIMEZONE
            or freeze.get("selector", {}).get("expert") != "M10R"
            or any(freeze.get(flag) is not True for flag in
                   ("no_backfill", "candidate_frozen_after_m12_freeze_only",
                    "all_policies_parallel", "no_early_policy_removal", "no_policy_winner_declared"))):
        raise CommandError("M12 frozen policy mismatch")
    aware_time(freeze["frozen_at"])
    m10_freeze, m10_hash = load_prospective_freeze(m10_root, candidate_root)
    if m10_hash != freeze["m10r_prospective_freeze"]["sha256"]:
        raise CommandError("M10R prospective freeze differs from M12 freeze")
    pinned = (
        (freeze["m10r_prospective_freeze"]["path"], m10_root / "prospective_freeze.json",
         m10_hash),
        (freeze["candidate_outcome_v2"]["freeze_path"], candidate_root / "freeze.json",
         freeze["candidate_outcome_v2"]["freeze_sha256"]),
        (freeze["selector"]["model_path"], m10_root / "m10r_model.joblib",
         freeze["selector"]["model_sha256"]),
    )
    for recorded_path, actual_path, expected_hash in pinned:
        if Path(recorded_path).resolve() != actual_path.resolve() or sha256(actual_path) != expected_hash:
            raise CommandError(f"M12 pinned asset hash/path mismatch: {actual_path}")
    for name in ("manifest", "report"):
        ref = freeze["development_reference_only"]
        reference = Path(ref[f"{name}_path"])
        if reference.resolve() != (root / ("manifest.json" if name == "manifest" else
                                         "m12_daily_reliability.json")).resolve() or sha256(reference) != ref[f"{name}_sha256"]:
            raise CommandError(f"M12 development {name} hash/path mismatch")
    if m10_freeze["candidate_outcome_v2"]["freeze_sha256"] != freeze["candidate_outcome_v2"]["freeze_sha256"]:
        raise CommandError("Candidate v2 freeze differs between M10R and M12")
    return freeze, digest


def eligible_shadow_rows(rows, freeze, freeze_hash):
    """Use only post-M12-freeze M10R scores; never rescore or backfill."""
    boundary = aware_time(freeze["frozen_at"])
    seen = set()
    eligible = []
    for row in rows:
        key = (int(row["match_id"]), int(row["outcome"]))
        if key in seen:
            raise CommandError(f"Duplicate M10R shadow candidate: {key}")
        seen.add(key)
        if row.get("m10_freeze_sha256") != freeze["m10r_prospective_freeze"]["sha256"]:
            raise CommandError("M10R shadow freeze hash mismatch")
        if row.get("candidate_freeze_sha256") != freeze["candidate_outcome_v2"]["freeze_sha256"]:
            raise CommandError("Candidate v2 shadow freeze hash mismatch")
        if aware_time(row["candidate_frozen_at"]) < boundary:
            continue
        odds = float(row["odds"])
        if not math.isfinite(odds):
            raise CommandError("Nonfinite M10R odds")
        if not 1.4 <= odds < 2.5:
            continue
        for field in ("market_probability", "rich_avg_probability", "m7r_probability",
                      "m10r_probability", "m10r_predicted_ev"):
            value = float(row[field])
            if not math.isfinite(value):
                raise CommandError(f"Nonfinite M10R shadow {field}")
        p = float(row["m10r_probability"])
        if not 0 <= p <= 1 or abs(float(row["m10r_predicted_ev"]) - (p * odds - 1)) > 1e-10:
            raise CommandError("M10R shadow probability/EV mismatch")
        eligible.append(row)
    return sorted(eligible, key=lambda row: (row["kickoff"], int(row["match_id"]), int(row["outcome"])))


def ranked_decisions(rows):
    return rank_by_day(choose_decisions(rows, "PRIMARY", "M10R"))


def policy_picks(day_rows, policy):
    policy_type = "TOP_K" if policy.startswith("M12_TOP") else "PROBABILITY_FLOOR"
    if policy_type == "TOP_K":
        k = int(policy.removeprefix("M12_TOP"))
        return day_rows[:k], policy_type
    floor = int(policy.removeprefix("M12_P")) / 100
    return [row for row in day_rows if row["selected_probability"] >= floor], policy_type


def build_day_rows(day, day_rows, finalized_at, freeze_hash):
    result = []
    for policy in POLICIES:
        picks, kind = policy_picks(day_rows, policy)
        weakest = min((float(row["selected_probability"]) for row in picks), default=None)
        for row in picks:
            result.append(dict(schema_version=1, experiment=EXPERIMENT,
                               policy=policy, policy_type=kind, local_date=day,
                               local_weekday=date.fromisoformat(day).strftime("%A"),
                               finalized_at=finalized_at, rank_in_day=int(row["rank_in_day"]),
                               match_id=int(row["match_id"]), kickoff=row["kickoff"],
                               outcome=int(row["outcome"]), outcome_key=row["outcome_key"],
                               odds=float(row["odds"]),
                               market_probability=float(row["market_probability"]),
                               rich_avg_probability=float(row["rich_avg_probability"]),
                               m7r_probability=float(row["m7r_probability"]),
                               m10r_probability=float(row["m10r_probability"]),
                               m10r_predicted_ev=float(row["predicted_ev"]),
                               daily_available_match_decisions=len(day_rows),
                               daily_weakest_selected_probability=weakest,
                               m12_freeze_sha256=freeze_hash))
    return result


def validate_ledgers(days, selections, freeze_hash, today=None, allow_incomplete=False):
    by_day = {}
    for row in days:
        day = row["local_date"]
        if day in by_day or row.get("m12_freeze_sha256") != freeze_hash:
            raise CommandError("Duplicate or wrong-freeze finalized M12 day")
        if today is not None and day >= today:
            raise CommandError("Current/future M12 day marked finalized")
        by_day[day] = row
    keys, counts = set(), defaultdict(lambda: defaultdict(int))
    for row in selections:
        day = row["local_date"]
        key = (row["policy"], day, int(row["match_id"]))
        if key in keys or row.get("m12_freeze_sha256") != freeze_hash or row["policy"] not in POLICIES:
            raise CommandError("Duplicate or wrong-freeze M12 selection")
        keys.add(key)
        if today is not None and day >= today:
            raise CommandError("Current/future M12 day has finalized selections")
        counts[day][row["policy"]] += 1
        if day not in by_day and not allow_incomplete:
            raise CommandError("M12 selection has no finalized day marker")
        if day in by_day and row["finalized_at"] != by_day[day]["finalized_at"]:
            raise CommandError("Finalized M12 day timestamp mismatch")
    for day, marker in by_day.items():
        if {policy: counts[day][policy] for policy in POLICIES} != marker["policy_counts"]:
            raise CommandError("Finalized M12 day selection count mismatch")
    return by_day, counts


def live_status(today, ranked, eligible, freeze_hash, scored_rows=None):
    day_rows = ranked.get(today, [])
    if scored_rows is None:
        scored_rows = eligible
    return dict(schema_version=1, experiment=EXPERIMENT, status="LIVE / NOT FINALIZED",
                local_date=today, m12_freeze_sha256=freeze_hash,
                candidates_scored=sum(local_date(row["kickoff"]).isoformat() == today for row in scored_rows),
                rich_primary_matches=len(day_rows),
                policy_counts={policy: len(policy_picks(day_rows, policy)[0]) for policy in POLICIES},
                weakest_probability_by_top_k={policy: min(
                    (row["selected_probability"] for row in policy_picks(day_rows, policy)[0]), default=None)
                    for policy in POLICIES if policy.startswith("M12_TOP")})


def collect(root, m10_root, candidate_root, now):
    root, m10_root = Path(root), Path(m10_root)
    freeze, digest = load_freeze(root, m10_root, candidate_root)
    root.mkdir(parents=True, exist_ok=True)
    for filename in (DAYS, SELECTIONS):
        path = root / filename
        if not path.exists():
            path.write_text("")
    today = now.astimezone(ZoneInfo(TIMEZONE)).date().isoformat()
    shadow_rows = read_jsonl(m10_root / "prospective_shadow.jsonl")
    eligible = eligible_shadow_rows(shadow_rows, freeze, digest)
    boundary = aware_time(freeze["frozen_at"])
    scored = [row for row in shadow_rows if aware_time(row["candidate_frozen_at"]) >= boundary]
    ranked = ranked_decisions(eligible)
    days = read_jsonl(root / DAYS)
    selections = read_jsonl(root / SELECTIONS)
    finalized, counts = validate_ledgers(days, selections, digest, today, allow_incomplete=True)
    first = aware_time(freeze["frozen_at"]).astimezone(ZoneInfo(TIMEZONE)).date()
    end = date.fromisoformat(today)
    new_days = []
    for offset in range((end - first).days):
        day = (first + timedelta(days=offset)).isoformat()
        if day in finalized:
            continue
        day_rows = ranked.get(day, [])
        existing = [row for row in selections if row["local_date"] == day]
        finalized_at = existing[0]["finalized_at"] if existing else now.isoformat()
        wanted = build_day_rows(day, day_rows, finalized_at, digest)
        if existing:
            if existing != wanted:
                raise CommandError(f"Incomplete or changed M12 selections for {day}")
        else:
            append_jsonl(root / SELECTIONS, wanted)
            selections.extend(wanted)
        marker = dict(schema_version=1, experiment=EXPERIMENT, local_date=day,
                      local_weekday=date.fromisoformat(day).strftime("%A"),
                      finalized_at=finalized_at, available_match_decisions=len(day_rows),
                      policy_counts={policy: len(policy_picks(day_rows, policy)[0]) for policy in POLICIES},
                      m12_freeze_sha256=digest)
        append_jsonl(root / DAYS, [marker])
        days.append(marker)
        new_days.append(day)
    status = live_status(today, ranked, eligible, digest, scored)
    temporary = root / (LIVE + ".tmp")
    temporary.write_text(json.dumps(status, indent=2, sort_keys=True) + "\n")
    temporary.replace(root / LIVE)
    validate_ledgers(days, selections, digest, today)
    return status, new_days, days, selections


def join_settlements(selections, settlement_rows, candidate_freeze_hash):
    settlements = {}
    for row in settlement_rows:
        if row.get("freeze_sha256") != candidate_freeze_hash:
            raise CommandError("Candidate settlement freeze hash mismatch")
        key = (int(row["match_id"]), int(row["outcome"]))
        if key in settlements:
            raise CommandError("Duplicate Candidate settlement")
        settlements[key] = row
    return [(row, settlements.get((int(row["match_id"]), int(row["outcome"]))))
            for row in selections]


def checkpoint_progress(n, checkpoints=CHECKPOINTS):
    next_point = next((point for point in checkpoints if n < point), None)
    return {"next": next_point, "progress": n if next_point is None else f"{n}/{next_point}",
            "status": "INSUFFICIENT PROSPECTIVE SAMPLE" if n < checkpoints[0] else "DESCRIPTIVE"}


def policy_summary(policy, days, joined):
    selected = [(row, result) for row, result in joined if row["policy"] == policy]
    settled = [(row, result) for row, result in selected if result is not None]
    counts = [sum(row["local_date"] == day["local_date"] for row, _ in selected) for day in days]
    daily_acc = []
    weakest = []
    for day in days:
        date_key = day["local_date"]
        day_settled = [bool(result["hit"]) for row, result in settled if row["local_date"] == date_key]
        if day_settled:
            daily_acc.append(mean(day_settled))
        if policy.startswith("M12_TOP"):
            day_rows = [row for row, _ in selected if row["local_date"] == date_key]
            if day_rows:
                weakest.append(min(row["m10r_probability"] for row in day_rows))
    n = len(settled)
    hit = mean(bool(result["hit"]) for _, result in settled) if n else None
    mean_p = mean(row["m10r_probability"] for row, _ in settled) if n else None
    profit = sum(float(row["odds"]) - 1 if result["hit"] else -1 for row, result in settled)
    return dict(picks=len(selected), settled=n, pending=len(selected)-n, accuracy=hit,
                mean_probability=mean_p, calibration_gap=hit-mean_p if n else None,
                average_odds=mean(row["odds"] for row, _ in settled) if n else None,
                profit_units=profit, roi=profit/n if n else None,
                finalized_days=len(days),
                days_with_at_least_1=sum(x >= 1 for x in counts),
                days_with_at_least_3=sum(x >= 3 for x in counts),
                days_with_at_least_5=sum(x >= 5 for x in counts),
                days_with_at_least_10=sum(x >= 10 for x in counts),
                median_picks_per_day=median(counts) if counts else None,
                min_picks_per_day=min(counts) if counts else None,
                max_picks_per_day=max(counts) if counts else None,
                days_reaching_full_k=sum(x >= int(policy.removeprefix("M12_TOP")) for x in counts)
                if policy.startswith("M12_TOP") else None,
                settled_days=len(daily_acc),
                mean_daily_accuracy=mean(daily_acc) if daily_acc else None,
                median_daily_accuracy=median(daily_acc) if daily_acc else None,
                min_daily_accuracy=min(daily_acc) if daily_acc else None,
                max_daily_accuracy=max(daily_acc) if daily_acc else None,
                accuracy_days={str(int(x*100)): sum(a >= x for a in daily_acc)
                               for x in (.6, .7, .8, .9, 1.0)},
                weakest_mean=mean(weakest) if weakest else None,
                weakest_median=median(weakest) if weakest else None,
                weakest_min=min(weakest) if weakest else None,
                weakest_max=max(weakest) if weakest else None,
                checkpoint=checkpoint_progress(n),
                selection_checkpoint=checkpoint_progress(len(selected)))
