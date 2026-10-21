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
from football.models import MatchStatistics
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
                       <= x["kickoff"] < row["kickoff"] - SETTLEMENT_GAP]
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

    result["reason"] = "DESCRIPTIVE_OUT_OF_TIME_ONLY_NOT_CERTIFIED"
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
        parser.add_argument("--max-matches", type=int, default=5000)

    def handle(self, *args, **options):
        max_matches = options["max_matches"]
        if not 100 <= max_matches <= 20000:
            raise ValueError("--max-matches must be in [100, 20000]")
        qs = (MatchStatistics.objects.filter(
            provider="api_football", match__status__in=("FT", "AET", "PEN"),
            match__home_score__isnull=False,
            match__away_score__isnull=False,
        ).order_by("-match__start_timestamp", "-match_id").values(
            "match_id", "match__start_timestamp", "match__tournament_id",
            "match__home_team_id", "match__away_team_id",
            "home_corners", "away_corners",
            "home_yellow_cards", "away_yellow_cards",
        )[:max_matches])
        rows = [{
            "match_id": obj["match_id"],
            "kickoff": obj["match__start_timestamp"],
            "tournament_id": obj["match__tournament_id"],
            "home_team_id": obj["match__home_team_id"],
            "away_team_id": obj["match__away_team_id"],
            "home_corners": obj["home_corners"],
            "away_corners": obj["away_corners"],
            "home_yellow_cards": obj["home_yellow_cards"],
            "away_yellow_cards": obj["away_yellow_cards"],
        } for obj in qs]
        self.stdout.write(json.dumps(evaluate(rows), ensure_ascii=False,
                                     indent=2, sort_keys=True))
