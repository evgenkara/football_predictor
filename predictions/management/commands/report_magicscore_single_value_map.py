"""Detailed value map for settled Magicscore single predictions."""

from collections import defaultdict
from statistics import mean
from zoneinfo import ZoneInfo

from django.core.management.base import BaseCommand

from predictions.management.commands.report_magicscore_v091 import (
    _predicted_outcome_median_odds,
)
from predictions.models import (
    ApiFootballOddsSnapshot,
    MagicscorePredictionSnapshot,
)
from predictions.services.magicscore_v091.constants import (
    MODEL_VERSION,
)
from predictions.services.official_picks import (
    extract_match_winner_consensus,
    model_probability,
)


CONFIDENCE_BANDS = (
    ("0.50-0.60", 0.50, 0.60),
    ("0.60-0.65", 0.60, 0.65),
    ("0.65-0.70", 0.65, 0.70),
    ("0.70-0.745", 0.70, 0.745),
    ("0.745-0.80", 0.745, 0.80),
    (">=0.80", 0.80, None),
)

ODDS_BANDS = (
    ("1.40-1.60", 1.40, 1.60),
    ("1.60-1.80", 1.60, 1.80),
    ("1.80-2.00", 1.80, 2.00),
    ("2.00-2.50", 2.00, 2.50),
    (">=2.50", 2.50, None),
)


def in_band(value, low, high):
    if value < low:
        return False

    if high is not None and value >= high:
        return False

    return True


def summarize(rows):
    if not rows:
        return None

    n = len(rows)
    wins = sum(1 for row in rows if row["correct"])
    accuracy = wins / n

    profit = sum(row["profit"] for row in rows)
    roi = profit / n

    avg_odds = mean(row["odds"] for row in rows)
    avg_model_p = mean(
        row["model_probability"]
        for row in rows
    )
    avg_market_p = mean(
        row["market_probability"]
        for row in rows
    )
    avg_edge = mean(
        row["edge"]
        for row in rows
    )
    avg_ev = mean(
        row["expected_value"]
        for row in rows
    )

    outcomes = defaultdict(int)

    for row in rows:
        outcomes[row["outcome"]] += 1

    calibration_gap = (
        accuracy - avg_model_p
    )

    market_realized_gap = (
        accuracy - avg_market_p
    )

    return {
        "n": n,
        "wins": wins,
        "accuracy": accuracy,
        "profit": profit,
        "roi": roi,
        "avg_odds": avg_odds,
        "avg_model_p": avg_model_p,
        "avg_market_p": avg_market_p,
        "avg_edge": avg_edge,
        "avg_ev": avg_ev,
        "calibration_gap": calibration_gap,
        "market_realized_gap": (
            market_realized_gap
        ),
        "H": outcomes["H"],
        "D": outcomes["D"],
        "A": outcomes["A"],
    }


def render(label, rows):
    stats = summarize(rows)

    if stats is None:
        return f"{label:<19} N=0"

    return (
        f"{label:<19} "
        f"N={stats['n']:<4} "
        f"hit={stats['accuracy'] * 100:>6.2f}% "
        f"odds={stats['avg_odds']:>5.2f} "
        f"ROI={stats['roi'] * 100:>+7.2f}% "
        f"Pmodel={stats['avg_model_p'] * 100:>6.2f}% "
        f"Pmarket={stats['avg_market_p'] * 100:>6.2f}% "
        f"edge={stats['avg_edge'] * 100:>+6.2f}pp "
        f"EV={stats['avg_ev'] * 100:>+7.2f}% "
        f"cal={stats['calibration_gap'] * 100:>+6.2f}pp "
        f"vsMkt={stats['market_realized_gap'] * 100:>+6.2f}pp "
        f"H/D/A={stats['H']}/{stats['D']}/{stats['A']}"
    )


class Command(BaseCommand):
    help = (
        "Analyze settled Magicscore singles by "
        "confidence, odds, outcome, edge and EV"
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--model-version",
            default=MODEL_VERSION,
        )
        parser.add_argument(
            "--min-odds",
            type=float,
            default=1.40,
        )
        parser.add_argument(
            "--timezone",
            default="Europe/Kyiv",
        )

    def handle(self, *args, **options):
        model_version = options["model_version"]
        min_odds = options["min_odds"]
        tz = ZoneInfo(options["timezone"])

        predictions = list(
            MagicscorePredictionSnapshot.objects
            .filter(
                model_version=model_version,
                settlement_status=(
                    MagicscorePredictionSnapshot
                    .SettlementStatus
                    .SETTLED
                ),
            )
            .order_by("kickoff", "id")
        )

        match_ids = {
            snapshot.match_id
            for snapshot in predictions
        }

        odds_by_match = defaultdict(list)

        for odds_snapshot in (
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
        ):
            if (
                odds_snapshot.captured_at
                < odds_snapshot.kickoff
            ):
                odds_by_match[
                    odds_snapshot.match_id
                ].append(odds_snapshot)

        rows = []
        missing_odds = 0
        missing_market = 0
        below_odds = 0

        for snapshot in predictions:
            odds_snapshots = odds_by_match.get(
                snapshot.match_id
            )

            if not odds_snapshots:
                missing_odds += 1
                continue

            odds_snapshot = odds_snapshots[-1]

            odds = _predicted_outcome_median_odds(
                odds_snapshot,
                snapshot.predicted_outcome,
            )

            if odds is None:
                missing_market += 1
                continue

            odds = float(odds)

            if odds < min_odds:
                below_odds += 1
                continue

            consensus = (
                extract_match_winner_consensus(
                    odds_snapshot
                )
            )

            if consensus is None:
                missing_market += 1
                continue

            outcome = snapshot.predicted_outcome

            if (
                outcome
                not in consensus[
                    "fair_probability"
                ]
            ):
                missing_market += 1
                continue

            probability = model_probability(
                snapshot
            )

            if probability is None:
                continue

            probability = float(probability)

            market_probability = float(
                consensus[
                    "fair_probability"
                ][outcome]
            )

            edge = (
                probability
                - market_probability
            )

            expected_value = (
                probability * odds - 1.0
            )

            profit = (
                odds - 1.0
                if snapshot.correct is True
                else -1.0
            )

            rows.append(
                {
                    "snapshot_id": snapshot.id,
                    "match_id": snapshot.match_id,
                    "kickoff": snapshot.kickoff,
                    "day": (
                        snapshot.kickoff
                        .astimezone(tz)
                        .date()
                    ),
                    "confidence": float(
                        snapshot.confidence
                    ),
                    "outcome": outcome,
                    "correct": (
                        snapshot.correct is True
                    ),
                    "odds": odds,
                    "model_probability": (
                        probability
                    ),
                    "market_probability": (
                        market_probability
                    ),
                    "edge": edge,
                    "expected_value": (
                        expected_value
                    ),
                    "profit": profit,
                }
            )

        self.stdout.write(
            "MAGICSCORE SINGLE VALUE MAP"
        )
        self.stdout.write("=" * 150)
        self.stdout.write(
            f"model: {model_version}"
        )
        self.stdout.write(
            f"minimum odds: {min_odds:.2f}"
        )
        self.stdout.write(
            f"settled predictions: "
            f"{len(predictions)}"
        )
        self.stdout.write(
            f"odds-qualified rows: "
            f"{len(rows)}"
        )
        self.stdout.write(
            f"missing odds: {missing_odds}"
        )
        self.stdout.write(
            f"missing market: {missing_market}"
        )
        self.stdout.write(
            f"below min odds: {below_odds}"
        )

        self.stdout.write("")
        self.stdout.write(
            "CONFIDENCE BANDS"
        )
        self.stdout.write("-" * 150)

        for label, low, high in (
            CONFIDENCE_BANDS
        ):
            band_rows = [
                row
                for row in rows
                if in_band(
                    row["confidence"],
                    low,
                    high,
                )
            ]

            self.stdout.write(
                render(label, band_rows)
            )

        self.stdout.write("")
        self.stdout.write(
            "DETAIL BY CONFIDENCE BAND"
        )
        self.stdout.write("=" * 150)

        for label, low, high in (
            CONFIDENCE_BANDS
        ):
            band_rows = [
                row
                for row in rows
                if in_band(
                    row["confidence"],
                    low,
                    high,
                )
            ]

            self.stdout.write("")
            self.stdout.write(
                f"[{label}]"
            )
            self.stdout.write(
                render("ALL", band_rows)
            )

            for outcome in ("H", "D", "A"):
                outcome_rows = [
                    row
                    for row in band_rows
                    if row["outcome"] == outcome
                ]

                if outcome_rows:
                    self.stdout.write(
                        render(
                            f"OUTCOME {outcome}",
                            outcome_rows,
                        )
                    )

            positive_ev = [
                row
                for row in band_rows
                if row["expected_value"] > 0
            ]

            nonpositive_ev = [
                row
                for row in band_rows
                if row["expected_value"] <= 0
            ]

            self.stdout.write(
                render(
                    "EV > 0",
                    positive_ev,
                )
            )

            self.stdout.write(
                render(
                    "EV <= 0",
                    nonpositive_ev,
                )
            )

            positive_edge = [
                row
                for row in band_rows
                if row["edge"] > 0
            ]

            nonpositive_edge = [
                row
                for row in band_rows
                if row["edge"] <= 0
            ]

            self.stdout.write(
                render(
                    "EDGE > 0",
                    positive_edge,
                )
            )

            self.stdout.write(
                render(
                    "EDGE <= 0",
                    nonpositive_edge,
                )
            )

            self.stdout.write(
                "  ODDS:"
            )

            for (
                odds_label,
                odds_low,
                odds_high,
            ) in ODDS_BANDS:
                odds_rows = [
                    row
                    for row in band_rows
                    if in_band(
                        row["odds"],
                        odds_low,
                        odds_high,
                    )
                ]

                if odds_rows:
                    self.stdout.write(
                        "    "
                        + render(
                            odds_label,
                            odds_rows,
                        )
                    )

        self.stdout.write("")
        self.stdout.write(
            "FOCUS: 0.65 <= CONFIDENCE < 0.70"
        )
        self.stdout.write("=" * 150)

        focus = [
            row
            for row in rows
            if (
                0.65
                <= row["confidence"]
                < 0.70
            )
        ]

        self.stdout.write(
            render("ALL", focus)
        )

        by_day = defaultdict(list)

        for row in focus:
            by_day[row["day"]].append(row)

        for day in sorted(by_day):
            self.stdout.write(
                render(
                    str(day),
                    by_day[day],
                )
            )
