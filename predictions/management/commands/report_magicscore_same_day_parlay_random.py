"""Monte Carlo audit of time-valid same-day Magicscore 2-leg parlays."""

import random
from collections import defaultdict
from statistics import mean, median
from zoneinfo import ZoneInfo

from django.core.management.base import BaseCommand

from predictions.management.commands.report_magicscore_telegram_parlay_backtest import (
    DEFAULT_MIN_ODDS,
    DEFAULT_TIMEZONE,
    _make_pair,
)
from predictions.management.commands.report_magicscore_v091 import (
    _predicted_outcome_median_odds,
)
from predictions.models import (
    ApiFootballOddsSnapshot,
    MagicscorePredictionSnapshot,
)
from predictions.services.magicscore_v091.constants import MODEL_VERSION


def percentile(values, q):
    values = sorted(values)

    if not values:
        return None

    index = int(round((len(values) - 1) * q))
    return values[index]


def simulate_day(rows, rng):
    rows = list(rows)
    rng.shuffle(rows)

    pairs = []
    waiting = None

    for current in rows:
        if waiting is None:
            waiting = current
            continue

        pair = _make_pair(waiting, current)

        if pair is not None:
            pairs.append(pair)
            waiting = None
        else:
            # Try chronological availability as fallback.
            if current["available_at"] < waiting["available_at"]:
                waiting, current = current, waiting

            pair = _make_pair(waiting, current)

            if pair is not None:
                pairs.append(pair)
                waiting = None
            else:
                waiting = current

    return pairs


class Command(BaseCommand):
    help = (
        "Monte Carlo random-pair audit preserving "
        "same-day and real-time availability"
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
            "--min-confidence",
            type=float,
            default=0.60,
        )
        parser.add_argument(
            "--max-confidence",
            type=float,
            default=None,
            help=(
                "Exclusive upper confidence bound. "
                "Example: 0.65 <= confidence < 0.70"
            ),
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
        parser.add_argument(
            "--timezone",
            default=DEFAULT_TIMEZONE,
        )

    def handle(self, *args, **options):
        model_version = options["model_version"]
        min_odds = options["min_odds"]
        min_confidence = options["min_confidence"]
        max_confidence = options["max_confidence"]
        simulations = options["simulations"]
        seed = options["seed"]
        tz = ZoneInfo(options["timezone"])

        if (
            max_confidence is not None
            and max_confidence <= min_confidence
        ):
            raise ValueError(
                "--max-confidence must be greater "
                "than --min-confidence"
            )

        prediction_filter = {
            "model_version": model_version,
            "settlement_status": (
                MagicscorePredictionSnapshot
                .SettlementStatus
                .SETTLED
            ),
            "confidence__gte": min_confidence,
        }

        if max_confidence is not None:
            prediction_filter[
                "confidence__lt"
            ] = max_confidence

        prediction_rows = list(
            MagicscorePredictionSnapshot.objects
            .filter(**prediction_filter)
            .values(
                "id",
                "match_id",
                "generated_at",
                "kickoff",
                "confidence",
                "predicted_outcome",
                "correct",
            )
        )

        match_ids = {
            row["match_id"]
            for row in prediction_rows
        }

        odds_by_match = defaultdict(list)

        for snapshot in (
            ApiFootballOddsSnapshot.objects
            .filter(
                snapshot_label="T24",
                match_id__in=match_ids,
                available=True,
            )
            .order_by("match_id", "captured_at")
        ):
            if snapshot.captured_at < snapshot.kickoff:
                odds_by_match[snapshot.match_id].append(snapshot)

        eligible = []

        for row in prediction_rows:
            snapshots = odds_by_match.get(row["match_id"])

            if not snapshots:
                continue

            odds_snapshot = snapshots[-1]

            odds = _predicted_outcome_median_odds(
                odds_snapshot,
                row["predicted_outcome"],
            )

            if odds is None or odds < min_odds:
                continue

            available_at = max(
                row["generated_at"],
                odds_snapshot.captured_at,
            )

            if available_at >= row["kickoff"]:
                continue

            eligible.append(
                {
                    **row,
                    "odds": float(odds),
                    "available_at": available_at,
                }
            )

        by_day = defaultdict(list)

        for row in eligible:
            day = row["kickoff"].astimezone(tz).date()
            by_day[day].append(row)

        rng = random.Random(seed)

        rois = []
        profits = []
        hits = []
        pair_counts = []

        for _ in range(simulations):
            pairs = []

            for day in sorted(by_day):
                pairs.extend(
                    simulate_day(
                        by_day[day],
                        rng,
                    )
                )

            if not pairs:
                continue

            profit = sum(
                pair["profit"]
                for pair in pairs
            )

            wins = sum(
                1
                for pair in pairs
                if pair["won"]
            )

            n = len(pairs)

            profits.append(profit)
            pair_counts.append(n)
            hits.append(100.0 * wins / n)
            rois.append(100.0 * profit / n)

        print(
            "MAGICSCORE SAME-DAY RANDOM PAIRING AUDIT"
        )
        print("=" * 90)
        print(f"confidence >= {min_confidence:.3f}")
        print(f"min odds: {min_odds:.2f}")
        print(f"eligible legs: {len(eligible)}")
        print(f"days: {len(by_day)}")
        print(f"simulations: {len(rois)}")
        print(f"seed: {seed}")
        print()

        if not rois:
            print("No valid simulations.")
            return

        profitable = sum(
            1 for roi in rois if roi > 0
        )

        print(
            f"pairs: mean={mean(pair_counts):.2f} "
            f"min={min(pair_counts)} "
            f"max={max(pair_counts)}"
        )
        print(
            f"hit rate: mean={mean(hits):.2f}% "
            f"median={median(hits):.2f}%"
        )
        print(
            f"profit: mean={mean(profits):+.2f}u "
            f"median={median(profits):+.2f}u"
        )
        print(
            f"ROI: mean={mean(rois):+.2f}% "
            f"median={median(rois):+.2f}%"
        )
        print(
            f"ROI P5={percentile(rois, 0.05):+.2f}% "
            f"P25={percentile(rois, 0.25):+.2f}% "
            f"P75={percentile(rois, 0.75):+.2f}% "
            f"P95={percentile(rois, 0.95):+.2f}%"
        )
        print(
            f"profitable simulations: "
            f"{100.0 * profitable / len(rois):.2f}%"
        )

        print()
        print("PER DAY")
        print("-" * 90)

        for day in sorted(by_day):
            rows = by_day[day]

            wins = sum(
                1 for row in rows if row["correct"]
            )

            print(
                f"{day} | legs={len(rows)} "
                f"single_hit={100.0 * wins / len(rows):.2f}%"
            )
