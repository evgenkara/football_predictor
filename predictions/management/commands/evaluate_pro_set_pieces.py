"""One read-only chronological backtest of corner/yellow count probabilities.

Example: python manage.py evaluate_pro_set_pieces --max-matches 5000
Walk-forward updates use only earlier match results; no DB writes, HTTP, odds,
future labels, parameter tuning on the test, or automatic release promotion.
"""
from collections import defaultdict
from datetime import timedelta
import json
from statistics import mean

from django.core.management.base import BaseCommand
from football.models import Match
from predictions.services.pro_set_piece_history import FINISHED, load_set_piece_rows
from predictions.services.pro_set_piece_counts import (
    HISTORY_DAYS, SETTLEMENT_GAP, TARGETS, _shape, _valid_count,
    negative_binomial_over, predict_from_history,
)


def evaluate(rows):
    """Last 25% of UTC dates is evaluated prequentially (walk-forward OOT)."""
    rows = sorted(rows, key=lambda x: (x["kickoff"], x["match_id"]))
    result = {
        "status": "SHADOW_NOT_QUALIFIED", "auto_publish": False,
        "total_verified": len(rows), "holdout": None, "markets": {},
    }
    if rows:
        unique_dates = sorted({r["kickoff"].date() for r in rows})
        result["date_coverage"] = {
            "first_kickoff": rows[0]["kickoff"].isoformat(),
            "last_kickoff": rows[-1]["kickoff"].isoformat(),
            "active_days": len(unique_dates),
            "calendar_days": (unique_dates[-1] - unique_dates[0]).days + 1,
            "provenance_before_own_kickoff": sum(
                1 for r in rows if r.get("observed_at") is not None
                and r["observed_at"] < r["kickoff"]
            ),
        }
    if len(rows) < 100:
        result["reason"] = "NOT_ENOUGH_VERIFIED_MATCHES"
        return result
    days = sorted({r["kickoff"].date() for r in rows})
    if len(days) < 28:
        result["reason"] = "NOT_ENOUGH_CALENDAR_DAYS"
        return result
    test_start = days[int(len(days) * 0.75)]
    result["holdout"] = {"start_day": test_start.isoformat(),
                         "days": len(days) - int(len(days) * 0.75)}
    for name, (_, _, lines) in TARGETS.items():
        result["markets"][name] = {
            f"over_{line}.5": {"n": 0, "candidate_brier": None,
                              "prior_brier": None, "delta_brier": None}
            for line in lines
        }
    outcomes = defaultdict(list)
    history_by_league = defaultdict(list)
    for row in rows:
        league = row["tournament_id"]
        history = history_by_league[league]
        if row["kickoff"].date() >= test_start:
            preview = predict_from_history(
                history, home_id=row["home_team_id"],
                away_id=row["away_team_id"], kickoff=row["kickoff"],
            )
            earlier = [x for x in history
                       if row["kickoff"] - timedelta(days=HISTORY_DAYS)
                       <= x["kickoff"] < row["kickoff"] - SETTLEMENT_GAP
                       and x.get("observed_at") is not None
                       and x["observed_at"] < row["kickoff"] - SETTLEMENT_GAP]
            for metric, (hf, af, lines) in TARGETS.items():
                candidate = preview[metric]
                if not candidate or not (_valid_count(row.get(hf), metric=metric)
                                         and _valid_count(row.get(af), metric=metric)):
                    continue
                totals = [x[hf] + x[af] for x in earlier
                          if _valid_count(x.get(hf), metric=metric)
                          and _valid_count(x.get(af), metric=metric)]
                if len(totals) < 30:
                    continue
                prior_mean = mean(totals)
                prior_shape = _shape(totals)
                observed = row[hf] + row[af]
                for threshold, pred in zip(lines, candidate["lines"]):
                    actual = int(observed >= threshold + 1)
                    base = negative_binomial_over(
                        prior_mean, prior_shape, threshold,
                    )
                    outcomes[(metric, threshold)].append(
                        ((pred["over"]-actual)**2, (base-actual)**2)
                    )
        history.append(row)

    result["reason"] = (
        "DESCRIPTIVE_OUT_OF_TIME_ONLY_NOT_CERTIFIED"
        if outcomes else "NO_CAUSALLY_ELIGIBLE_HOLDOUT_PREDICTIONS"
    )
    result["total_scored_market_observations"] = sum(len(x) for x in outcomes.values())
    for (metric, threshold), pairs in outcomes.items():
        a, b = mean(x[0] for x in pairs), mean(x[1] for x in pairs)
        result["markets"][metric][f"over_{threshold}.5"] = {
            "n": len(pairs), "candidate_brier": round(a, 6),
            "prior_brier": round(b, 6),
            "delta_brier": round(a - b, 6),
        }
    return result


class Command(BaseCommand):
    help = "No-HTTP read-only chronological retrospective test for corners/yellows."

    def add_arguments(self, parser):
        parser.add_argument("--max-matches", type=int, default=15000)

    def handle(self, *args, **options):
        max_matches = options["max_matches"]
        if not 100 <= max_matches <= 20000:
            raise ValueError("--max-matches must be in [100, 20000]")
        qs = Match.objects.filter(
            status__in=FINISHED,
            home_score__isnull=False, away_score__isnull=False,
        ).order_by("-start_timestamp", "-pk").only(
            "id", "start_timestamp", "tournament_id",
            "home_team_id", "away_team_id",
        )
        rows, sources = load_set_piece_rows(qs, limit=max_matches)
        report = evaluate(rows)
        report["source_observations"] = sources
        report["eligible_matches"] = len(rows)
        report["cohort_size"] = min(max_matches, qs.count())
        report["cohort_coverage"] = {
            "first_selected_kickoff": rows[0]["kickoff"].isoformat() if rows else None,
            "last_selected_kickoff": rows[-1]["kickoff"].isoformat() if rows else None,
            "fraction_eligible": round(len(rows) / report["cohort_size"], 4)
            if report["cohort_size"] else 0.0,
        }
        self.stdout.write(json.dumps(report, ensure_ascii=False,
                                     indent=2, sort_keys=True))
