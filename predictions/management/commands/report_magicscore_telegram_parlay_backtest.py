"""Time-valid Telegram-style Magicscore 2-leg parlay backtest."""

from collections import defaultdict
from datetime import datetime, time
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
from predictions.services.magicscore_v091.constants import MODEL_VERSION


DEFAULT_MIN_ODDS = 1.40
DEFAULT_TIMEZONE = "Europe/Kyiv"
DEFAULT_DAILY_CUTOFF_HOUR = 12


CONFIDENCE_GROUPS = (
    (">=0.60", 0.60, None),
    ("0.60-0.649", 0.60, 0.65),
    ("0.65-0.699", 0.65, 0.70),
    ("0.70-0.744", 0.70, 0.745),
    (">=0.745", 0.745, None),
)


def _single_profit(row):
    if row["correct"]:
        return row["odds"] - 1.0
    return -1.0


def _single_stats(rows):
    if not rows:
        return None

    wins = sum(1 for row in rows if row["correct"])
    profit = sum(_single_profit(row) for row in rows)

    return {
        "n": len(rows),
        "wins": wins,
        "hit": 100.0 * wins / len(rows),
        "avg_odds": mean(row["odds"] for row in rows),
        "profit": profit,
        "roi": 100.0 * profit / len(rows),
    }


def _make_pair(first, second):
    decision_at = max(
        first["available_at"],
        second["available_at"],
    )

    # Critical time-valid condition:
    # at the instant the parlay can be built,
    # neither match may already have started.
    if decision_at >= first["kickoff"]:
        return None

    if decision_at >= second["kickoff"]:
        return None

    parlay_odds = first["odds"] * second["odds"]
    won = bool(first["correct"] and second["correct"])

    return {
        "first": first,
        "second": second,
        "decision_at": decision_at,
        "odds": parlay_odds,
        "won": won,
        "profit": (
            parlay_odds - 1.0
            if won
            else -1.0
        ),
    }


def _pair_sequential(rows):
    """
    Greedy real-time pairing.

    First available eligible prediction waits for the next one.
    If its match starts before another eligible prediction becomes
    available, it expires and cannot be used in a parlay.
    """
    rows = sorted(
        rows,
        key=lambda row: (
            row["available_at"],
            row["id"],
        ),
    )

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
            continue

        # The waiting leg has expired by the time current appeared.
        waiting = current

    return pairs


def _pair_same_day(rows, tz):
    """
    Greedy sequential pairing, but both matches must kick off
    on the same local calendar day.
    """
    groups = defaultdict(list)

    for row in rows:
        local_day = row["kickoff"].astimezone(tz).date()
        groups[local_day].append(row)

    pairs = []

    for day in sorted(groups):
        pairs.extend(
            _pair_sequential(groups[day])
        )

    return sorted(
        pairs,
        key=lambda pair: pair["decision_at"],
    )


def _pair_best_two_at_cutoff(
    rows,
    tz,
    cutoff_hour,
):
    """
    "Express of the Day" simulation.

    At a fixed local clock time, select the two highest-confidence
    eligible predictions for matches kicking off that local day.

    No prediction or odds captured after the cutoff can be used.
    """
    by_day = defaultdict(list)

    for row in rows:
        day = row["kickoff"].astimezone(tz).date()
        by_day[day].append(row)

    pairs = []

    for day in sorted(by_day):
        cutoff_local = datetime.combine(
            day,
            time(hour=cutoff_hour),
            tzinfo=tz,
        )

        candidates = [
            row
            for row in by_day[day]
            if (
                row["available_at"] <= cutoff_local
                and cutoff_local < row["kickoff"]
            )
        ]

        candidates.sort(
            key=lambda row: (
                -row["confidence"],
                row["available_at"],
                row["id"],
            )
        )

        if len(candidates) < 2:
            continue

        first = candidates[0]
        second = candidates[1]

        pair = _make_pair(first, second)

        if pair is None:
            continue

        # For this strategy the actual publication/bet moment
        # is the fixed daily cutoff, not merely available_at.
        if cutoff_local >= first["kickoff"]:
            continue

        if cutoff_local >= second["kickoff"]:
            continue

        pair["decision_at"] = cutoff_local
        pairs.append(pair)

    return pairs


def _parlay_stats(pairs):
    if not pairs:
        return None

    ordered = sorted(
        pairs,
        key=lambda pair: pair["decision_at"],
    )

    wins = sum(1 for pair in ordered if pair["won"])
    profit = sum(pair["profit"] for pair in ordered)

    equity = 0.0
    peak = 0.0
    max_drawdown = 0.0

    losing_streak = 0
    max_losing_streak = 0

    for pair in ordered:
        equity += pair["profit"]
        peak = max(peak, equity)

        max_drawdown = max(
            max_drawdown,
            peak - equity,
        )

        if pair["won"]:
            losing_streak = 0
        else:
            losing_streak += 1
            max_losing_streak = max(
                max_losing_streak,
                losing_streak,
            )

    leg_rows = []

    for pair in ordered:
        leg_rows.append(pair["first"])
        leg_rows.append(pair["second"])

    singles = _single_stats(leg_rows)

    return {
        "pairs": len(ordered),
        "wins": wins,
        "hit": 100.0 * wins / len(ordered),
        "avg_odds": mean(
            pair["odds"]
            for pair in ordered
        ),
        "profit": profit,
        "roi": 100.0 * profit / len(ordered),
        "dd": max_drawdown,
        "lls": max_losing_streak,
        "single_n": singles["n"],
        "single_hit": singles["hit"],
        "single_roi": singles["roi"],
        "single_profit": singles["profit"],
    }


def _in_confidence_group(
    confidence,
    lower,
    upper,
):
    if confidence < lower:
        return False

    if upper is not None and confidence >= upper:
        return False

    return True


class Command(BaseCommand):
    help = (
        "Time-valid Telegram-style backtest of "
        "Magicscore 2-leg parlays"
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
            "--timezone",
            default=DEFAULT_TIMEZONE,
        )

        parser.add_argument(
            "--daily-cutoff-hour",
            type=int,
            default=DEFAULT_DAILY_CUTOFF_HOUR,
        )

    def handle(self, *args, **options):
        model_version = options["model_version"]
        min_odds = options["min_odds"]
        tz_name = options["timezone"]
        cutoff_hour = options["daily_cutoff_hour"]

        if not 0 <= cutoff_hour <= 23:
            raise ValueError(
                "--daily-cutoff-hour must be between 0 and 23"
            )

        tz = ZoneInfo(tz_name)

        settled = list(
            MagicscorePredictionSnapshot.objects
            .filter(
                model_version=model_version,
                settlement_status=(
                    MagicscorePredictionSnapshot
                    .SettlementStatus
                    .SETTLED
                ),
            )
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

        self.stdout.write(
            "MAGICSCORE TELEGRAM TIME-VALID "
            "2-LEG PARLAY BACKTEST"
        )
        self.stdout.write("=" * 110)

        self.stdout.write(
            f"model version: {model_version}"
        )
        self.stdout.write(
            f"settled predictions: {len(settled)}"
        )
        self.stdout.write(
            f"minimum odds: {min_odds:.2f}"
        )
        self.stdout.write(
            f"timezone: {tz_name}"
        )
        self.stdout.write(
            f"Express-of-Day cutoff: "
            f"{cutoff_hour:02d}:00 local"
        )

        match_ids = {
            row["match_id"]
            for row in settled
        }

        odds_by_match = defaultdict(list)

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

            odds_by_match[
                odds_snapshot.match_id
            ].append(odds_snapshot)

        eligible = []

        no_odds_snapshot = 0
        no_valid_price = 0
        invalid_time = 0

        for row in settled:
            outcome = row["predicted_outcome"]

            if outcome not in {"H", "D", "A"}:
                continue

            snapshots = odds_by_match.get(
                row["match_id"],
                [],
            )

            if not snapshots:
                no_odds_snapshot += 1
                continue

            # Use the latest actually captured pre-match odds snapshot.
            odds_snapshot = snapshots[-1]

            odds = _predicted_outcome_median_odds(
                odds_snapshot,
                outcome,
            )

            if odds is None or odds < min_odds:
                no_valid_price += 1
                continue

            # Prediction and bookmaker price must both exist.
            available_at = max(
                row["generated_at"],
                odds_snapshot.captured_at,
            )

            # If either becomes available after kickoff,
            # this leg could never have been used.
            if available_at >= row["kickoff"]:
                invalid_time += 1
                continue

            eligible.append(
                {
                    **row,
                    "confidence": float(
                        row["confidence"]
                    ),
                    "odds": float(odds),
                    "odds_captured_at": (
                        odds_snapshot.captured_at
                    ),
                    "available_at": available_at,
                }
            )

        eligible.sort(
            key=lambda row: (
                row["available_at"],
                row["id"],
            )
        )

        self.stdout.write("")
        self.stdout.write(
            f"time-valid odds-qualified legs: "
            f"{len(eligible)}"
        )
        self.stdout.write(
            f"missing available odds snapshot: "
            f"{no_odds_snapshot}"
        )
        self.stdout.write(
            f"odds missing/below threshold: "
            f"{no_valid_price}"
        )
        self.stdout.write(
            f"invalid timing: {invalid_time}"
        )

        if eligible:
            first_time = eligible[0]["available_at"]
            last_time = eligible[-1]["available_at"]

            self.stdout.write(
                "availability range: "
                f"{first_time} -> {last_time}"
            )

        self.stdout.write("")
        self.stdout.write(
            "RULE: available_at = "
            "max(prediction.generated_at, odds.captured_at)"
        )
        self.stdout.write(
            "RULE: a pair is valid only when decision_at "
            "< kickoff for BOTH legs"
        )
        self.stdout.write("")

        for label, lower, upper in CONFIDENCE_GROUPS:
            rows = [
                row
                for row in eligible
                if _in_confidence_group(
                    row["confidence"],
                    lower,
                    upper,
                )
            ]

            self.stdout.write("=" * 110)
            self.stdout.write(
                f"CONFIDENCE {label} | eligible legs={len(rows)}"
            )
            self.stdout.write("=" * 110)

            singles = _single_stats(rows)

            if singles:
                self.stdout.write(
                    "ALL ELIGIBLE SINGLES | "
                    f"N={singles['n']} "
                    f"hit={singles['hit']:.2f}% "
                    f"avg_odds={singles['avg_odds']:.2f} "
                    f"profit={singles['profit']:+.2f}u "
                    f"ROI={singles['roi']:+.2f}%"
                )
            else:
                self.stdout.write(
                    "ALL ELIGIBLE SINGLES | N=0"
                )

            strategies = (
                (
                    "SEQUENTIAL",
                    _pair_sequential(rows),
                ),
                (
                    "SAME-DAY",
                    _pair_same_day(
                        rows,
                        tz,
                    ),
                ),
                (
                    f"BEST-2 @{cutoff_hour:02d}:00",
                    _pair_best_two_at_cutoff(
                        rows,
                        tz,
                        cutoff_hour,
                    ),
                ),
            )

            for strategy_name, pairs in strategies:
                self._write_strategy(
                    strategy_name,
                    pairs,
                )

            self.stdout.write("")

    def _write_strategy(
        self,
        strategy_name,
        pairs,
    ):
        stats = _parlay_stats(pairs)

        if stats is None:
            self.stdout.write(
                f"{strategy_name:<16} | pairs=0"
            )
            return

        self.stdout.write(
            f"{strategy_name:<16} | "
            f"pairs={stats['pairs']} "
            f"hit={stats['hit']:.2f}% "
            f"avg_odds={stats['avg_odds']:.2f} "
            f"profit={stats['profit']:+.2f}u "
            f"ROI={stats['roi']:+.2f}% "
            f"DD={stats['dd']:.2f}u "
            f"LLS={stats['lls']} "
            f"| same legs as singles: "
            f"N={stats['single_n']} "
            f"hit={stats['single_hit']:.2f}% "
            f"profit={stats['single_profit']:+.2f}u "
            f"ROI={stats['single_roi']:+.2f}%"
        )
