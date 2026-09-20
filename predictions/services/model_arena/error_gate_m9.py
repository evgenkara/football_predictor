"""Research-only M9 error gate helpers; one M7R decision per match."""

from collections import defaultdict
from datetime import datetime
from zoneinfo import ZoneInfo

import numpy as np
from sklearn.metrics import brier_score_loss, log_loss, roc_auc_score


FEATURES = (
    "m7r_probability", "predicted_ev", "odds", "market_probability",
    "market_rank", "is_market_favorite", "outcome_H", "outcome_D",
    "outcome_A", "m2b_probability", "m3b_probability", "m4_probability",
    "m5_probability", "m6_probability", "fp3_avg_probability",
    "rich_avg_probability", "all5_avg_probability", "three_model_std",
    "three_model_range", "five_model_std", "five_model_range",
    "m5_m6_abs_gap", "m7r_market_gap", "m7r_rich_gap", "m7r_all5_gap",
    "m7r_fp3_gap", "fp3_market_gap", "rich_market_gap",
    "all5_market_gap", "candidate_count", "best_ev", "second_best_ev",
    "ev_gap_best_second", "best_probability", "second_best_probability",
    "probability_gap_best_second", "hours_to_kickoff",
)
OUTCOME_ORDER = {"H": 0, "D": 1, "A": 2}
COVERAGES = (1.0, 0.75, 0.50, 0.25, 0.10)
ODDS_BINS = ((1.40, 1.60), (1.60, 1.80), (1.80, 2.00),
             (2.00, 2.25), (2.25, 2.50), (2.50, 2.75), (2.75, 3.001))


def choose_decisions(rows, probabilities):
    """Sort by EV, probability, H/D/A; use zero for absent runner-up."""
    if len(rows) != len(probabilities):
        raise ValueError("Rows/probabilities length mismatch")
    groups = defaultdict(list)
    for row, probability in zip(rows, probabilities):
        probability = float(probability)
        odds = float(row["odds"])
        if not np.isfinite(probability) or not 0 <= probability <= 1:
            raise ValueError("Invalid M7R probability")
        if not np.isfinite(odds) or not 1.40 <= odds <= 3.00:
            raise ValueError("Invalid candidate odds")
        if row["outcome_key"] not in OUTCOME_ORDER:
            raise ValueError("Invalid outcome key")
        groups[int(row["match_id"])].append((row, probability, probability * odds - 1))
    decisions = []
    for match_id, candidates in groups.items():
        ordered = sorted(candidates, key=lambda x: (
            -x[2], -x[1], OUTCOME_ORDER[x[0]["outcome_key"]]))
        row, probability, ev = ordered[0]
        runner = ordered[1] if len(ordered) > 1 else None
        second_ev = runner[2] if runner else 0.0
        second_probability = runner[1] if runner else 0.0
        decision = dict(row)
        decision.update(
            m7r_probability=probability, predicted_ev=ev,
            candidate_count=len(ordered), best_ev=ev,
            second_best_ev=second_ev, ev_gap_best_second=ev - second_ev,
            best_probability=probability,
            second_best_probability=second_probability,
            probability_gap_best_second=probability - second_probability,
            error_target=1 - int(bool(row["hit"])),
        )
        decision["five_model_std"] = float(np.std([
            float(row[f"m{i}_probability"]) for i in ("2b", "3b", "4", "5", "6")]))
        decisions.append(decision)
    decisions.sort(key=lambda x: (x["kickoff"], int(x["match_id"])))
    if len(decisions) != len({int(x["match_id"]) for x in decisions}):
        raise ValueError("More than one decision per match")
    return decisions


def feature_vector(row):
    p = [float(row[f"m{i}_probability"]) for i in ("2b", "3b", "4", "5", "6")]
    market = float(row["market_probability"])
    fp3 = float(row["fp3_avg_probability"])
    rich = float(row["rich_avg_probability"])
    all5 = float(row["all5_avg_probability"])
    m7 = float(row["m7r_probability"])
    three, five = np.asarray(p[:3]), np.asarray(p)
    values = np.asarray((
        m7, float(row["predicted_ev"]), float(row["odds"]), market,
        float(row["market_rank"]), float(bool(row["is_market_favorite"])),
        *(float(row["outcome_key"] == key) for key in ("H", "D", "A")),
        *p, fp3, rich, all5, float(np.std(three)), float(np.ptp(three)),
        float(np.std(five)), float(np.ptp(five)), abs(p[3] - p[4]),
        m7 - market, m7 - rich, m7 - all5, m7 - fp3,
        fp3 - market, rich - market, all5 - market,
        float(row["candidate_count"]), float(row["best_ev"]),
        float(row["second_best_ev"]), float(row["ev_gap_best_second"]),
        float(row["best_probability"]), float(row["second_best_probability"]),
        float(row["probability_gap_best_second"]), float(row["hours_to_kickoff"]),
    ), dtype=float)
    if len(values) != len(FEATURES) or not np.all(np.isfinite(values)):
        raise ValueError("Non-finite or mismatched M9 feature vector")
    return values


def probability_metrics(decisions, probabilities):
    y = np.asarray([r["error_target"] for r in decisions], dtype=int)
    p = np.asarray(probabilities, dtype=float)
    if not len(y) or len(y) != len(p) or not np.all(np.isfinite(p)):
        raise ValueError("Invalid metrics input")
    p = np.clip(p, 1e-9, 1 - 1e-9)
    return dict(n=len(y), actual_error_rate=float(np.mean(y)),
                mean_predicted_error=float(np.mean(p)),
                calibration_gap=float(np.mean(y) - np.mean(p)),
                logloss=float(log_loss(y, p, labels=[0, 1])),
                brier=float(brier_score_loss(y, p)),
                roc_auc=float(roc_auc_score(y, p)) if len(np.unique(y)) == 2 else None)


def coverage_summaries(decisions, probability_key, descending=False):
    ordered = sorted(decisions, key=lambda r: (
        -r[probability_key] if descending else r[probability_key],
        r["kickoff"], int(r["match_id"])))
    all_days = sorted({datetime.fromisoformat(r["kickoff"]).astimezone(
        ZoneInfo("Europe/Kyiv")).date().isoformat() for r in decisions})
    output = {}
    for fraction in COVERAGES:
        n = max(1, int(np.ceil(len(ordered) * fraction)))
        picks = ordered[:n]
        hits = sum(int(bool(r["hit"])) for r in picks)
        profit = sum(float(r["odds"]) - 1 if r["hit"] else -1 for r in picks)
        counts = {day: 0 for day in all_days}
        for row in picks:
            day = datetime.fromisoformat(row["kickoff"]).astimezone(
                ZoneInfo("Europe/Kyiv")).date().isoformat()
            counts[day] += 1
        output[f"{fraction:.0%}"] = dict(
            n=n, coverage=n / len(ordered), accuracy=hits / n,
            error_rate=1 - hits / n,
            average_odds=float(np.mean([r["odds"] for r in picks])),
            profit_units=profit, roi=profit / n,
            mean_m7r_probability=float(np.mean([r["m7r_probability"] for r in picks])),
            mean_m9_error_probability=float(np.mean([r["m9_error_probability"] for r in picks])),
            daily_availability=dict(number_of_calendar_days=len(all_days),
                days_with_at_least_1_pick=sum(v > 0 for v in counts.values()),
                median_picks_per_day=float(np.median(list(counts.values()))),
                min_picks_per_day=min(counts.values()), max_picks_per_day=max(counts.values())),
        )
    return output


def breakdowns(decisions):
    def describe(rows):
        if not rows:
            return dict(n=0, actual_error_rate=None, mean_m9_error_probability=None)
        return dict(n=len(rows), actual_error_rate=float(np.mean([r["error_target"] for r in rows])),
                    mean_m9_error_probability=float(np.mean([r["m9_error_probability"] for r in rows])))
    outcome = {key: describe([r for r in decisions if r["outcome_key"] == key])
               for key in ("H", "D", "A")}
    odds = {f"{low:.2f}-{(3.0 if high > 3 else high - .01):.2f}":
            describe([r for r in decisions if low <= float(r["odds"]) < high])
            for low, high in ODDS_BINS}
    ordered = sorted(decisions, key=lambda r: (r["five_model_std"], r["kickoff"], r["match_id"]))
    quintiles = {str(i + 1): describe(ordered[int(i * len(ordered) / 5):int((i + 1) * len(ordered) / 5)])
                 for i in range(5)}
    return dict(outcome=outcome, odds=odds, disagreement_quintile=quintiles)
