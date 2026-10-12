"""Fixed, descriptive daily reliability policies over frozen candidate scores."""

from collections import defaultdict
from datetime import datetime
from zoneinfo import ZoneInfo

import numpy as np


TIMEZONE = "Europe/Kyiv"
K_VALUES = (1, 3, 5, 10, 20)
PROBABILITY_FLOORS = (0.50, 0.55, 0.60, 0.65, 0.70)
SELECTORS = ("MARKET", "M7R", "M10R")
UNIVERSES = ("PRIMARY", "SHADOW")
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
OUTCOME_ORDER = {"H": 0, "D": 1, "A": 2}
PROBABILITY_FIELDS = {"MARKET": "market_probability",
                      "M7R": "m7r_probability", "M10R": "m10r_probability"}


def local_date(kickoff):
    value = datetime.fromisoformat(kickoff)
    if value.tzinfo is None:
        raise ValueError("Naive kickoff")
    return value.astimezone(ZoneInfo(TIMEZONE)).date()


def in_universe(row, universe):
    odds = float(row["odds"])
    if universe == "PRIMARY":
        return 1.40 <= odds < 2.50
    if universe == "SHADOW":
        return 1.40 <= odds <= 3.00
    raise ValueError(f"Unknown M12 universe: {universe}")


def choose_decisions(rows, universe, selector):
    """Exactly one outcome per match; frozen probability-first tie rules."""
    field = PROBABILITY_FIELDS[selector]
    groups = defaultdict(list)
    for row in rows:
        if in_universe(row, universe):
            probability = float(row[field])
            odds = float(row["odds"])
            if not np.isfinite(probability) or not 0 <= probability <= 1:
                raise ValueError("Invalid selector probability")
            if row["outcome_key"] not in OUTCOME_ORDER:
                raise ValueError("Invalid outcome key")
            groups[int(row["match_id"])].append(row)
    chosen = []
    for candidates in groups.values():
        def rank(row):
            p, odds = float(row[field]), float(row["odds"])
            tie = odds if selector == "MARKET" else -(p * odds - 1)
            return (-p, tie, OUTCOME_ORDER[row["outcome_key"]])
        winner = min(candidates, key=rank)
        selected = dict(winner)
        p = float(selected[field])
        selected.update(selector=selector, universe=universe,
                        selected_probability=p, predicted_ev=p * float(selected["odds"]) - 1)
        chosen.append(selected)
    chosen.sort(key=lambda row: (row["kickoff"], int(row["match_id"])))
    if len(chosen) != len({row["match_id"] for row in chosen}):
        raise ValueError("More than one M12 decision per match")
    return chosen


def rank_by_day(decisions):
    groups = defaultdict(list)
    for row in decisions:
        groups[local_date(row["kickoff"]).isoformat()].append(row)
    ranked = {}
    for day, rows in sorted(groups.items()):
        ordered = sorted(rows, key=lambda row: (-row["selected_probability"],
                                                 -row["predicted_ev"],
                                                 int(row["match_id"]),
                                                 OUTCOME_ORDER[row["outcome_key"]]))
        ranked[day] = [{**row, "local_date": day,
                        "local_weekday": local_date(row["kickoff"]).strftime("%A"),
                        "rank_in_day": index}
                       for index, row in enumerate(ordered, start=1)]
    return ranked


def select_policy(ranked, *, k=None, floor=None):
    if (k is None) == (floor is None):
        raise ValueError("Specify exactly one fixed M12 policy")
    selected = {}
    for day, rows in ranked.items():
        selected[day] = (rows[:k] if k is not None else
                         [row for row in rows if row["selected_probability"] >= floor])
        if k is not None and len(selected[day]) > k:
            raise ValueError("TOP-K exceeded K")
    return selected


def summarize_policy(ranked, selected, *, k=None):
    days = tuple(sorted(ranked))
    picks = [row for day in days for row in selected[day]]
    n = len(picks)
    counts = np.asarray([len(selected[day]) for day in days], dtype=float)
    daily_accuracy = [float(np.mean([int(bool(row["hit"])) for row in selected[day]]))
                      for day in days if selected[day]]
    weakest = [min(row["selected_probability"] for row in selected[day])
               for day in days if selected[day]]
    mean_p = float(np.mean([row["selected_probability"] for row in picks])) if n else None
    accuracy = float(np.mean([int(bool(row["hit"])) for row in picks])) if n else None
    profit = sum(float(row["odds"]) - 1 if row["hit"] else -1 for row in picks)
    quantiles = {f"p{q:02d}_picks_per_day": float(np.percentile(counts, q)) if len(days) else None
                 for q in (10, 25, 50, 75, 90)}
    return dict(
        selections_n=n, calendar_days=len(days), hit_rate=accuracy,
        error_rate=1 - accuracy if accuracy is not None else None,
        mean_predicted_probability=mean_p,
        calibration_gap=accuracy - mean_p if n else None,
        average_odds=float(np.mean([row["odds"] for row in picks])) if n else None,
        profit_units=profit, roi=profit / n if n else None,
        days_with_at_least_1=int(sum(counts >= 1)),
        days_with_at_least_3=int(sum(counts >= 3)),
        days_with_at_least_5=int(sum(counts >= 5)),
        days_with_at_least_10=int(sum(counts >= 10)),
        days_reaching_full_k=int(sum(counts >= k)) if k is not None else None,
        median_selections_per_day=float(np.median(counts)) if len(days) else None,
        min_selections_per_day=int(np.min(counts)) if len(days) else None,
        max_selections_per_day=int(np.max(counts)) if len(days) else None,
        **quantiles,
        median_daily_accuracy=float(np.median(daily_accuracy)) if daily_accuracy else None,
        min_daily_accuracy=min(daily_accuracy) if daily_accuracy else None,
        max_daily_accuracy=max(daily_accuracy) if daily_accuracy else None,
        days_accuracy_at_least_70=sum(value >= .70 for value in daily_accuracy),
        days_accuracy_at_least_80=sum(value >= .80 for value in daily_accuracy),
        days_accuracy_at_least_90=sum(value >= .90 for value in daily_accuracy),
        mean_daily_accuracy=float(np.mean(daily_accuracy)) if daily_accuracy else None,
        std_daily_accuracy=float(np.std(daily_accuracy)) if daily_accuracy else None,
        mean_daily_floor_probability=float(np.mean(weakest)) if weakest else None,
        median_daily_floor_probability=float(np.median(weakest)) if weakest else None,
        min_daily_floor_probability=min(weakest) if weakest else None,
        max_daily_floor_probability=max(weakest) if weakest else None,
    )


def daily_records(ranked, selected, universe, selector, policy):
    records = []
    for day, available in ranked.items():
        picks = selected[day]
        records.append(dict(universe=universe, selector=selector, policy=policy,
                            local_date=day, local_weekday=local_date(available[0]["kickoff"]).strftime("%A"),
                            available_decisions=len(available), selections_n=len(picks),
                            accuracy=float(np.mean([row["hit"] for row in picks])) if picks else None,
                            daily_floor_probability=min(row["selected_probability"] for row in picks) if picks else None))
    return records


def raw_weekday_inventory(close_rows):
    """No pre-cutoff M10R scores: raw availability only, one match per group."""
    sets = {name: {day: set() for day in WEEKDAYS}
            for name in ("candidate_matches", "rich_matches", "primary_raw_rich_matches")}
    for row in close_rows:
        weekday = local_date(row["kickoff"]).strftime("%A")
        match_id = int(row["match_id"])
        sets["candidate_matches"][weekday].add(match_id)
        if row["rich_available"] is True:
            sets["rich_matches"][weekday].add(match_id)
            if in_universe(row, "PRIMARY"):
                sets["primary_raw_rich_matches"][weekday].add(match_id)
    return {day: {name: len(sets[name][day]) for name in sets} for day in WEEKDAYS}
