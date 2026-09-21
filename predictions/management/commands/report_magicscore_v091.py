"""Report prospective Magicscore v0.9.1 prediction performance."""

from collections import defaultdict
from statistics import mean, median

from django.core.management.base import BaseCommand

from predictions.models import (
    ApiFootballOddsSnapshot,
    MagicscorePredictionSnapshot,
)
from predictions.services.magicscore_v091.constants import MODEL_VERSION


BUCKETS = (
    (0.50, "0.50"),
    (0.60, "0.60"),
    (0.65, "0.65"),
    (0.70, "0.70"),
    (0.745, "0.745"),
    (0.80, "0.80"),
    (0.85, "0.85"),
)

MIN_ODDS = 1.40


def percentage(numerator, denominator):
    if denominator == 0:
        return "N/A"
    return f"{100.0 * numerator / denominator:.2f}%"


def _raw_rows(raw):
    if isinstance(raw, dict):
        response = raw.get("response")

        if isinstance(response, list):
            return response

        if isinstance(response, dict):
            return [response]

        if "bookmakers" in raw:
            return [raw]

    if isinstance(raw, list):
        return raw

    return []


def _outcome_key(value):
    value = str(value or "").strip().lower()

    return {
        "home": "H",
        "1": "H",
        "draw": "D",
        "x": "D",
        "away": "A",
        "2": "A",
    }.get(value)


def _predicted_outcome_median_odds(odds_snapshot, predicted_outcome):
    """
    Return median bookmaker odds for the model-predicted outcome.

    Only complete valid 1X2 markets are used, matching the Telegram
    eligibility research methodology.
    """
    bookmaker_markets = {}

    for row in _raw_rows(odds_snapshot.raw_data or {}):
        for bookmaker in row.get("bookmakers", []) or []:
            bookmaker_id = bookmaker.get("id") or bookmaker.get("name")

            if bookmaker_id is None:
                continue

            for bet in bookmaker.get("bets", []) or []:
                bet_name = str(bet.get("name") or "").strip().lower()

                if bet_name not in {
                    "match winner",
                    "1x2",
                    "fulltime result",
                    "full time result",
                    "match result",
                }:
                    continue

                values = {}

                for item in bet.get("values", []) or []:
                    outcome = _outcome_key(item.get("value"))

                    if outcome is None:
                        continue

                    try:
                        odd = float(item.get("odd"))
                    except (TypeError, ValueError):
                        continue

                    if odd <= 1.0:
                        continue

                    values[outcome] = odd

                if {"H", "D", "A"}.issubset(values):
                    bookmaker_markets[str(bookmaker_id)] = values

    predicted_odds = [
        market[predicted_outcome]
        for market in bookmaker_markets.values()
        if predicted_outcome in market
    ]

    if not predicted_odds:
        return None

    return float(median(predicted_odds))


class Command(BaseCommand):
    help = "Report settled Magicscore v0.9.1 prospective prediction accuracy"

    def add_arguments(self, parser):
        parser.add_argument("--model-version", default=MODEL_VERSION)

    def handle(self, *args, **options):
        snapshots = MagicscorePredictionSnapshot.objects.filter(
            model_version=options["model_version"]
        )

        settled = snapshots.filter(
            settlement_status=(
                MagicscorePredictionSnapshot
                .SettlementStatus
                .SETTLED
            )
        )

        settled_n = settled.count()

        self.stdout.write(f"total snapshots: {snapshots.count()}")

        self.stdout.write(
            "pending: "
            + str(
                snapshots.filter(
                    settlement_status=(
                        MagicscorePredictionSnapshot
                        .SettlementStatus
                        .PENDING
                    )
                ).count()
            )
        )

        self.stdout.write(f"settled: {settled_n}")

        self.stdout.write(
            "void: "
            + str(
                snapshots.filter(
                    settlement_status=(
                        MagicscorePredictionSnapshot
                        .SettlementStatus
                        .VOID
                    )
                ).count()
            )
        )

        self._write_group(
            "overall settled",
            settled,
            settled_n,
        )

        high_confidence = settled.filter(
            high_confidence=True
        )

        self._write_group(
            "high-confidence settled",
            high_confidence,
            settled_n,
            include_coverage=True,
        )

        self._write_group(
            "non-HC",
            settled.filter(
                high_confidence=False
            ),
            settled_n,
        )

        self.stdout.write(
            "confidence buckets:"
        )

        for threshold, threshold_label in BUCKETS:
            bucket = settled.filter(
                confidence__gte=threshold
            )

            self._write_group(
                f">= {threshold_label}",
                bucket,
                settled_n,
                include_coverage=True,
            )

        self._write_odds_report(
            settled,
            settled_n,
        )

    def _write_group(
        self,
        label,
        queryset,
        settled_n,
        include_coverage=False,
    ):
        count = queryset.count()

        correct = queryset.filter(
            correct=True
        ).count()

        fields = [
            f"N={count}"
        ]

        if include_coverage:
            fields.append(
                f"coverage={percentage(count, settled_n)}"
            )

        fields.append(
            f"accuracy={percentage(correct, count)}"
        )

        self.stdout.write(
            f"{label}: "
            + " ".join(fields)
        )

    def _write_odds_report(
        self,
        settled,
        settled_n,
    ):
        settled_rows = list(
            settled.values(
                "id",
                "match_id",
                "confidence",
                "predicted_outcome",
                "correct",
            )
        )

        if not settled_rows:
            self.stdout.write("")
            self.stdout.write(
                f"odds >= {MIN_ODDS:.2f}: no settled predictions"
            )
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
            if odds_snapshot.captured_at >= odds_snapshot.kickoff:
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
                or predicted_odds < MIN_ODDS
            ):
                continue

            qualified.append(
                {
                    **row,
                    "predicted_odds": predicted_odds,
                }
            )

        self.stdout.write("")
        self.stdout.write(
            f"odds-qualified predictions "
            f"(predicted outcome odds >= {MIN_ODDS:.2f}):"
        )

        self._write_odds_group(
            "overall",
            qualified,
            settled_n,
        )

        self.stdout.write(
            "odds-qualified confidence buckets:"
        )

        for threshold, threshold_label in BUCKETS:
            bucket = [
                row
                for row in qualified
                if float(
                    row["confidence"]
                ) >= threshold
            ]

            self._write_odds_group(
                f">= {threshold_label}",
                bucket,
                settled_n,
            )

        self.stdout.write(
            "odds-qualified outcomes:"
        )

        for outcome in ("H", "D", "A"):
            bucket = [
                row
                for row in qualified
                if row["predicted_outcome"] == outcome
            ]

            self._write_odds_group(
                outcome,
                bucket,
                settled_n,
                include_coverage=False,
            )

    def _write_odds_group(
        self,
        label,
        rows,
        settled_n,
        include_coverage=True,
    ):
        count = len(rows)

        correct = sum(
            row["correct"] is True
            for row in rows
        )

        fields = [
            f"N={count}"
        ]

        if include_coverage:
            fields.append(
                f"coverage={percentage(count, settled_n)}"
            )

        fields.append(
            f"accuracy={percentage(correct, count)}"
        )

        if count:
            average_odds = mean(
                row["predicted_odds"]
                for row in rows
            )

            profit = sum(
                (
                    row["predicted_odds"] - 1.0
                    if row["correct"] is True
                    else -1.0
                )
                for row in rows
            )

            roi = 100.0 * profit / count

            fields.append(
                f"avg_odds={average_odds:.2f}"
            )

            fields.append(
                f"ROI={roi:+.2f}%"
            )
        else:
            fields.append(
                "avg_odds=N/A"
            )
            fields.append(
                "ROI=N/A"
            )

        self.stdout.write(
            f"{label}: "
            + " ".join(fields)
        )
