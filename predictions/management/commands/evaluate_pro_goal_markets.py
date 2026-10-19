"""Read-only out-of-time assessment of PRO 2.0 goal-family candidates.

Historical settled v0.9.1 snapshots only. No HTTP, training, writes or promotion.
The results are DESCRIPTIVE, not approval for production publication.
"""
from __future__ import annotations

import math
import statistics
from datetime import date

from django.core.management.base import BaseCommand, CommandError
from django.db.models import F, Q

from predictions.models import MagicscorePredictionSnapshot
from predictions.services.product_sync import MODEL_VERSION, SNAPSHOT_LABEL
from predictions.services.pro_analytics_goals import (
    coherent_goal_market_candidate, exact_score_probability,
)


MARKETS = ("btts", "over_2_5", "home_over_1_5", "away_over_0_5")
# Assess 90-minute outcomes only. AET/PEN final scores may include extra time
# or shootouts and must not be mixed into regulation-goals markets.


def _outcomes(row):
    h, a = int(row["home_score"]), int(row["away_score"])
    return {
        "btts": int(h >= 1 and a >= 1),
        "over_2_5": int(h + a >= 3),
        "home_over_1_5": int(h >= 2),
        "away_over_0_5": int(a >= 1),
    }


def _candidate(row, prefix):
    params = {
        "lambda_home": row[prefix + "_lambda_home"],
        "lambda_away": row[prefix + "_lambda_away"],
        "target_1x2": (row["p_home"], row["p_draw"], row["p_away"]),
    }
    result = coherent_goal_market_candidate(**params)
    actual_score_p = exact_score_probability(
        **params,
        home_goals=int(row["home_score"]),
        away_goals=int(row["away_score"]),
    )
    return {
        "btts": result["btts_yes"],
        "over_2_5": result["total_over"]["over_2.5"],
        "home_over_1_5": result["team_total_over"]["home"]["over_1.5"],
        "away_over_0_5": result["team_total_over"]["away"]["over_0.5"],
        "actual_score_p": actual_score_p,
    }


def _paired_report(deltas):
    n = len(deltas)
    if not n:
        return {"n": 0, "delta_brier": None, "ci95": None}
    m = statistics.mean(deltas)
    se = statistics.stdev(deltas) / math.sqrt(n) if n >= 2 else float("nan")
    return {
        "n": n,
        "delta_brier": round(m, 6),
        "ci95": [round(m - 1.96 * se, 6), round(m + 1.96 * se, 6)]
        if n >= 2 else None,
    }


def evaluate_rows(rows):
    """Chronological train 70% -> untouched later test 30%; never re-fit."""
    sorted_rows = sorted(rows, key=lambda r: (r["kickoff"], r["id"]))
    split = int(len(sorted_rows) * .70)
    train, test = sorted_rows[:split], sorted_rows[split:]
    result = {
        "total_valid_settled": len(sorted_rows),
        "train": len(train), "test": len(test),
        "status": "SHADOW_NOT_QUALIFIED",
        "market_results": {},
        "excluded_test_candidates": {"ad": 0, "sos": 0},
    }
    if len(train) < 80 or len(test) < 40:
        result["reason"] = "INSUFFICIENT_CHRONOLOGICAL_TRAIN_TEST"
        return result
    # Baseline is fitted ONLY on the earlier split, fixed before test.
    baseline = {
        name: sum(_outcomes(r)[name] for r in train) / len(train)
        for name in MARKETS
    }
    for variant in ("ad", "sos"):
        deltas = {name: [] for name in MARKETS}
        score_nll = []
        for row in test:
            try:
                values = _candidate(row, variant)
            except (ValueError, TypeError, OverflowError, KeyError):
                result["excluded_test_candidates"][variant] += 1
                continue
            actual = _outcomes(row)
            for name in MARKETS:
                brier_model = (values[name] - actual[name]) ** 2
                brier_baseline = (baseline[name] - actual[name]) ** 2
                deltas[name].append(brier_model - brier_baseline)
            score_nll.append(-math.log(max(values["actual_score_p"], 1e-15)))
        result["market_results"][variant] = {
            name: _paired_report(deltas[name])
            for name in MARKETS
        }
        result["market_results"][variant]["exact_score"] = {
            "n": len(score_nll),
            "mean_nll": round(statistics.mean(score_nll), 6)
            if score_nll else None,
            "reference": "descriptive_only_no_exact_score_baseline",
        }
    result["train_last_kickoff"] = train[-1]["kickoff"].isoformat()
    result["test_first_kickoff"] = test[0]["kickoff"].isoformat()
    result["baseline_rates"] = baseline
    result["reason"] = "OUT_OF_TIME_DESCRIPTIVE_NOT_RELEASE_QUALIFICATION"
    return result


class Command(BaseCommand):
    help = "Read-only out-of-time goal market evaluation from settled saved predictions"

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=10000)
        parser.add_argument("--through", default=None, help="Optional UTC cutoff YYYY-MM-DD")

    def handle(self, *args, **options):
        limit = options["limit"]
        if not 1 <= limit <= 100000:
            raise CommandError("--limit must be in [1, 100000]")
        queryset = MagicscorePredictionSnapshot.objects.filter(
            model_version=MODEL_VERSION,
            snapshot_label__iexact=SNAPSHOT_LABEL,
            settled=True,
            settlement_status="SETTLED",
            home_score__isnull=False,
            away_score__isnull=False,
            kickoff=F("match__start_timestamp"),
            generated_at__lt=F("kickoff"),
            data_cutoff__lt=F("kickoff"),
            data_cutoff__lte=F("generated_at"),
            artifact_fit_cutoff__lte=F("generated_at"),
        ).filter(
            Q(match__status__iexact="FT")
            | Q(match__status__iexact="FINISHED")
        )
        if options["through"]:
            try:
                cutoff = date.fromisoformat(options["through"])
            except ValueError as exc:
                raise CommandError("--through must be YYYY-MM-DD") from exc
            queryset = queryset.filter(kickoff__date__lte=cutoff)
        columns = [
            "id", "kickoff", "p_home", "p_draw", "p_away",
            "ad_lambda_home", "ad_lambda_away",
            "sos_lambda_home", "sos_lambda_away",
            "home_score", "away_score", "match__home_score",
            "match__away_score",
        ]
        # Choose the most recent settled samples, then evaluate them
        # chronologically inside evaluate_rows() (never a random split).
        rows = [
            row for row in queryset.order_by("-kickoff", "-pk")
            .values(*columns)[:limit]
            if row["home_score"] == row["match__home_score"]
            and row["away_score"] == row["match__away_score"]
        ]
        result = evaluate_rows(rows)
        self.stdout.write(
            "PRO GOALS OUT-OF-TIME: " + str(result)
        )
        self.stdout.write("HTTP=0 DB_WRITES=0 AUTO_PUBLISH=0")
