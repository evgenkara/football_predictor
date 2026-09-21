"""Backtest Magicscore v0.9.1 predictions as 2-leg parlays."""

import math
import random
from statistics import mean, median

from django.core.management.base import BaseCommand

from predictions.management.commands.report_magicscore_v091 import (
    BUCKETS,
    MIN_ODDS as DEFAULT_MIN_ODDS,
    _predicted_outcome_median_odds,
)
from predictions.models import (
    ApiFootballOddsSnapshot,
    MagicscorePredictionSnapshot,
)
from predictions.services.magicscore_v091.constants import MODEL_VERSION


OUTCOME_SEGMENTS = (
    ("ALL", None),
    ("H", {"H"}),
    ("A", {"A"}),
    ("H+A", {"H", "A"}),
)


def percentage(value):
    if value is None:
        return "N/A"
    return f"{value:.2f}%"


def _percentile(values, fraction):
    if not values:
        return None

    ordered = sorted(values)

    if len(ordered) == 1:
        return ordered[0]

    position = (len(ordered) - 1) * fraction
    lower = math.floor(position)
    upper = math.ceil(position)

    if lower == upper:
        return ordered[lower]

    weight = position - lower

    return (
        ordered[lower] * (1.0 - weight)
        + ordered[upper] * weight
    )


def _single_stats(rows):
    count = len(rows)

    if not count:
        return None

    wins = sum(
        1
        for row in rows
        if row["correct"]
    )

    profit = sum(
        (
            row["predicted_odds"] - 1.0
            if row["correct"]
            else -1.0
        )
        for row in rows
    )

    return {
        "count": count,
        "wins": wins,
        "accuracy": 100.0 * wins / count,
        "avg_odds": mean(
            row["predicted_odds"]
            for row in rows
        ),
        "profit": profit,
        "roi": 100.0 * profit / count,
    }


def _parlay_stats(rows):
    """
    Pair adjacent predictions:

      0 + 1
      2 + 3
      4 + 5
      ...

    If the number of predictions is odd, the final prediction is ignored.
    """
    pair_count = len(rows) // 2

    if pair_count == 0:
        return None

    profits = []
    odds_values = []
    wins = 0
    longest_losing_streak = 0
    current_losing_streak = 0

    equity = 0.0
    peak = 0.0
    max_drawdown = 0.0

    for index in range(0, pair_count * 2, 2):
        first = rows[index]
        second = rows[index + 1]

        parlay_odds = (
            first["predicted_odds"]
            * second["predicted_odds"]
        )

        won = bool(
            first["correct"]
            and second["correct"]
        )

        if won:
            profit = parlay_odds - 1.0
            wins += 1
            current_losing_streak = 0
        else:
            profit = -1.0
            current_losing_streak += 1
            longest_losing_streak = max(
                longest_losing_streak,
                current_losing_streak,
            )

        odds_values.append(parlay_odds)
        profits.append(profit)

        equity += profit
        peak = max(peak, equity)
        max_drawdown = max(
            max_drawdown,
            peak - equity,
        )

    total_profit = sum(profits)

    return {
        "count": pair_count,
        "wins": wins,
        "hit_rate": 100.0 * wins / pair_count,
        "avg_odds": mean(odds_values),
        "profit": total_profit,
        "roi": 100.0 * total_profit / pair_count,
        "max_drawdown": max_drawdown,
        "longest_losing_streak": longest_losing_streak,
    }


def _random_pairing_stats(
    rows,
    simulations,
    seed,
):
    if len(rows) < 2 or simulations <= 0:
        return None

    rng = random.Random(seed)
    rois = []

    for _ in range(simulations):
        shuffled = list(rows)
        rng.shuffle(shuffled)

        stats = _parlay_stats(shuffled)

        if stats is not None:
            rois.append(stats["roi"])

    if not rois:
        return None

    profitable = sum(
        1
        for roi in rois
        if roi > 0.0
    )

    return {
        "simulations": len(rois),
        "mean_roi": mean(rois),
        "median_roi": median(rois),
        "p5_roi": _percentile(rois, 0.05),
        "p95_roi": _percentile(rois, 0.95),
        "profitable_pct": (
            100.0 * profitable / len(rois)
        ),
        "min_roi": min(rois),
        "max_roi": max(rois),
    }


class Command(BaseCommand):
    help = (
        "Backtest settled Magicscore v0.9.1 predictions "
        "as chronological and random 2-leg parlays"
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--model-version",
            default=MODEL_VERSION,
        )
        parser.add_argument(
            "--min-odds",
            type=float,
            default=DEFAULT_MIN_ODDS,
        )
        parser.add_argument(
            "--simulations",
            type=int,
            default=10000,
        )
        parser.add_argument(
            "--seed",
            type=int,
            default=20260919,
        )

    def handle(self, *args, **options):
        model_version = options["model_version"]
        min_odds = options["min_odds"]
        simulations = options["simulations"]
        seed = options["seed"]

        settled = (
            MagicscorePredictionSnapshot.objects
            .filter(
                model_version=model_version,
                settlement_status=(
                    MagicscorePredictionSnapshot
                    .SettlementStatus
                    .SETTLED
                ),
            )
            .order_by("id")
        )

        settled_rows = list(
            settled.values(
                "id",
                "match_id",
                "confidence",
                "predicted_outcome",
                "correct",
            )
        )

        self.stdout.write(
            "MAGICSCORE 2-LEG PARLAY BACKTEST"
        )
        self.stdout.write(
            "=" * 100
        )
        self.stdout.write(
            f"model version: {model_version}"
        )
        self.stdout.write(
            f"settled snapshots: {len(settled_rows)}"
        )
        self.stdout.write(
            f"minimum predicted-outcome odds: {min_odds:.2f}"
        )
        self.stdout.write(
            f"random simulations: {simulations}"
        )
        self.stdout.write(
            f"random seed: {seed}"
        )

        if not settled_rows:
            return

        match_ids = {
            row["match_id"]
            for row in settled_rows
        }

        latest_pre_match_odds = {}

        odds_queryset = (
            ApiFootballOddsSnapshot.objects
            .filter(
                snapshot_label="T24",
                match_id__in=match_ids,
                available=True,
            )
            .order_by(
                "match_id",
                "captured_at",
            )
        )

        for odds_snapshot in odds_queryset:
            if (
                odds_snapshot.captured_at
                >= odds_snapshot.kickoff
            ):
                continue

            latest_pre_match_odds[
                odds_snapshot.match_id
            ] = odds_snapshot

        qualified = []

        for row in settled_rows:
            predicted_outcome = row[
                "predicted_outcome"
            ]

            if predicted_outcome not in {
                "H",
                "D",
                "A",
            }:
                continue

            odds_snapshot = latest_pre_match_odds.get(
                row["match_id"]
            )

            if odds_snapshot is None:
                continue

            predicted_odds = (
                _predicted_outcome_median_odds(
                    odds_snapshot,
                    predicted_outcome,
                )
            )

            if (
                predicted_odds is None
                or predicted_odds < min_odds
            ):
                continue

            qualified.append(
                {
                    **row,
                    "confidence": float(
                        row["confidence"] or 0.0
                    ),
                    "predicted_odds": float(
                        predicted_odds
                    ),
                }
            )

        self.stdout.write(
            f"odds-qualified predictions: {len(qualified)}"
        )

        unique_matches = len(
            {
                row["match_id"]
                for row in qualified
            }
        )

        self.stdout.write(
            f"unique matches: {unique_matches}"
        )

        duplicate_rows = (
            len(qualified)
            - unique_matches
        )

        if duplicate_rows:
            self.stdout.write(
                self.style.WARNING(
                    "WARNING: "
                    f"{duplicate_rows} extra prediction rows "
                    "belong to already represented matches. "
                    "Results should be reviewed before treating "
                    "this as a Telegram-ready strategy."
                )
            )

        self.stdout.write("")
        self.stdout.write(
            "Pair order for CHRONO is prediction snapshot ID ascending."
        )
        self.stdout.write(
            "Every parlay uses a flat 1-unit stake."
        )
        self.stdout.write(
            "RANDOM repeatedly shuffles the same prediction set "
            "and pairs adjacent rows."
        )
        self.stdout.write("")

        threshold_groups = [
            (None, "ALL CONF"),
            *BUCKETS,
        ]

        for threshold, label in threshold_groups:
            if threshold is None:
                threshold_rows = list(qualified)
            else:
                threshold_rows = [
                    row
                    for row in qualified
                    if row["confidence"] >= threshold
                ]

            self.stdout.write(
                "=" * 100
            )
            self.stdout.write(
                f"CONFIDENCE {label}"
            )
            self.stdout.write(
                "=" * 100
            )

            for (
                segment_name,
                allowed_outcomes,
            ) in OUTCOME_SEGMENTS:
                if allowed_outcomes is None:
                    rows = list(threshold_rows)
                else:
                    rows = [
                        row
                        for row in threshold_rows
                        if row["predicted_outcome"]
                        in allowed_outcomes
                    ]

                self._write_segment(
                    segment_name=segment_name,
                    rows=rows,
                    simulations=simulations,
                    seed=seed,
                )

            self.stdout.write("")

    def _write_segment(
        self,
        *,
        segment_name,
        rows,
        simulations,
        seed,
    ):
        singles = _single_stats(rows)

        if singles is None:
            self.stdout.write(
                f"{segment_name:<4} | N=0"
            )
            return

        chronological = _parlay_stats(rows)

        random_stats = _random_pairing_stats(
            rows,
            simulations,
            seed,
        )

        single_text = (
            f"single N={singles['count']}"
            f" hit={singles['accuracy']:.2f}%"
            f" odds={singles['avg_odds']:.2f}"
            f" ROI={singles['roi']:+.2f}%"
        )

        if chronological is None:
            chrono_text = "chrono=N/A"
        else:
            chrono_text = (
                f"chrono N={chronological['count']}"
                f" hit={chronological['hit_rate']:.2f}%"
                f" odds={chronological['avg_odds']:.2f}"
                f" ROI={chronological['roi']:+.2f}%"
                f" profit={chronological['profit']:+.2f}u"
                f" DD={chronological['max_drawdown']:.2f}u"
                f" LLS={chronological['longest_losing_streak']}"
            )

        if random_stats is None:
            random_text = "random=N/A"
        else:
            random_text = (
                f"random mean={random_stats['mean_roi']:+.2f}%"
                f" median={random_stats['median_roi']:+.2f}%"
                f" P5={random_stats['p5_roi']:+.2f}%"
                f" P95={random_stats['p95_roi']:+.2f}%"
                f" profitable={random_stats['profitable_pct']:.2f}%"
            )

        self.stdout.write(
            f"{segment_name:<4} | "
            f"{single_text} | "
            f"{chrono_text} | "
            f"{random_text}"
        )
