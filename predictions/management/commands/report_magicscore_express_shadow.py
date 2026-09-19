"""Report prospective Magicscore shadow express performance."""

from collections import defaultdict
from statistics import mean

from django.core.management.base import BaseCommand

from predictions.models import (
    MagicscoreExpressPick,
    MagicscorePredictionSnapshot,
)


STRATEGIES = (
    (
        "MSX060",
        "express_1x2_shadow_060_v1",
    ),
    (
        "MSX065",
        "express_1x2_shadow_065_v1",
    ),
)


def _pick_state(pick):
    legs = list(pick.legs.all())

    if len(legs) != 2:
        return {
            "status": "INVALID",
            "legs": legs,
        }

    statuses = [
        leg.prediction_snapshot.settlement_status
        for leg in legs
    ]

    void_value = (
        MagicscorePredictionSnapshot
        .SettlementStatus
        .VOID
    )

    pending_value = (
        MagicscorePredictionSnapshot
        .SettlementStatus
        .PENDING
    )

    settled_value = (
        MagicscorePredictionSnapshot
        .SettlementStatus
        .SETTLED
    )

    if void_value in statuses:
        return {
            "status": "VOID",
            "legs": legs,
        }

    if pending_value in statuses:
        return {
            "status": "PENDING",
            "legs": legs,
        }

    if not all(
        status == settled_value
        for status in statuses
    ):
        return {
            "status": "INVALID",
            "legs": legs,
        }

    won = all(
        leg.prediction_snapshot.correct is True
        for leg in legs
    )

    resolved_at_values = [
        leg.prediction_snapshot.settled_at
        for leg in legs
        if leg.prediction_snapshot.settled_at
        is not None
    ]

    if resolved_at_values:
        resolved_at = max(resolved_at_values)
    else:
        resolved_at = max(
            leg.prediction_snapshot.kickoff
            for leg in legs
        )

    profit = (
        pick.combined_odds - 1.0
        if won
        else -1.0
    )

    return {
        "status": "WIN" if won else "LOSS",
        "legs": legs,
        "won": won,
        "profit": profit,
        "resolved_at": resolved_at,
    }


def _max_drawdown(settled_rows):
    equity = 0.0
    peak = 0.0
    max_dd = 0.0

    for row in sorted(
        settled_rows,
        key=lambda item: (
            item["state"]["resolved_at"],
            item["pick"].id,
        ),
    ):
        equity += row["state"]["profit"]

        peak = max(
            peak,
            equity,
        )

        max_dd = max(
            max_dd,
            peak - equity,
        )

    return max_dd


def _longest_losing_streak(settled_rows):
    longest = 0
    current = 0

    for row in sorted(
        settled_rows,
        key=lambda item: (
            item["state"]["resolved_at"],
            item["pick"].id,
        ),
    ):
        if row["state"]["status"] == "LOSS":
            current += 1
            longest = max(
                longest,
                current,
            )
        else:
            current = 0

    return longest


class Command(BaseCommand):
    help = (
        "Report prospective MSX060/MSX065 "
        "shadow express performance"
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--recent",
            type=int,
            default=10,
            help=(
                "Number of latest express picks "
                "shown per strategy"
            ),
        )

    def handle(self, *args, **options):
        recent_limit = max(
            0,
            options["recent"],
        )

        self.stdout.write(
            "MAGICSCORE EXPRESS SHADOW REPORT"
        )
        self.stdout.write(
            "=" * 110
        )
        self.stdout.write(
            "stake model: flat 1.00 unit per express"
        )
        self.stdout.write(
            "VOID: excluded from settled ROI"
        )
        self.stdout.write(
            "WIN: both frozen legs correct"
        )
        self.stdout.write("")

        for (
            strategy_name,
            selection_version,
        ) in STRATEGIES:
            picks = list(
                MagicscoreExpressPick.objects
                .filter(
                    selection_version=(
                        selection_version
                    ),
                )
                .prefetch_related(
                    "legs__prediction_snapshot"
                )
                .order_by(
                    "selected_at",
                    "id",
                )
            )

            rows = [
                {
                    "pick": pick,
                    "state": _pick_state(pick),
                }
                for pick in picks
            ]

            pending = [
                row
                for row in rows
                if row["state"]["status"]
                == "PENDING"
            ]

            settled = [
                row
                for row in rows
                if row["state"]["status"]
                in {"WIN", "LOSS"}
            ]

            void = [
                row
                for row in rows
                if row["state"]["status"]
                == "VOID"
            ]

            invalid = [
                row
                for row in rows
                if row["state"]["status"]
                == "INVALID"
            ]

            wins = sum(
                1
                for row in settled
                if row["state"]["status"]
                == "WIN"
            )

            losses = (
                len(settled) - wins
            )

            profit = sum(
                row["state"]["profit"]
                for row in settled
            )

            roi = (
                100.0 * profit / len(settled)
                if settled
                else None
            )

            hit_rate = (
                100.0 * wins / len(settled)
                if settled
                else None
            )

            avg_odds = (
                mean(
                    row["pick"].combined_odds
                    for row in settled
                )
                if settled
                else None
            )

            all_avg_odds = (
                mean(
                    pick.combined_odds
                    for pick in picks
                )
                if picks
                else None
            )

            drawdown = (
                _max_drawdown(settled)
                if settled
                else 0.0
            )

            lls = (
                _longest_losing_streak(
                    settled
                )
                if settled
                else 0
            )

            self.stdout.write(
                "=" * 110
            )

            self.stdout.write(
                f"{strategy_name} | "
                f"{selection_version}"
            )

            self.stdout.write(
                "=" * 110
            )

            self.stdout.write(
                f"total: {len(rows)} | "
                f"pending: {len(pending)} | "
                f"settled: {len(settled)} | "
                f"void: {len(void)} | "
                f"invalid: {len(invalid)}"
            )

            self.stdout.write(
                f"wins: {wins} | "
                f"losses: {losses}"
            )

            if settled:
                self.stdout.write(
                    f"hit rate: "
                    f"{hit_rate:.2f}%"
                )

                self.stdout.write(
                    f"avg settled odds: "
                    f"{avg_odds:.3f}"
                )

                self.stdout.write(
                    f"profit: {profit:+.2f}u"
                )

                self.stdout.write(
                    f"ROI: {roi:+.2f}%"
                )

                self.stdout.write(
                    f"max drawdown: "
                    f"{drawdown:.2f}u"
                )

                self.stdout.write(
                    f"longest losing streak: "
                    f"{lls}"
                )
            else:
                self.stdout.write(
                    "hit rate: N/A"
                )
                self.stdout.write(
                    "profit: +0.00u"
                )
                self.stdout.write(
                    "ROI: N/A"
                )

            if all_avg_odds is not None:
                self.stdout.write(
                    f"avg odds all frozen picks: "
                    f"{all_avg_odds:.3f}"
                )

            by_day = defaultdict(
                lambda: {
                    "total": 0,
                    "pending": 0,
                    "settled": 0,
                    "wins": 0,
                    "profit": 0.0,
                }
            )

            for row in rows:
                pick = row["pick"]
                state = row["state"]

                day = (
                    pick.metadata.get(
                        "local_day"
                    )
                    or pick.selected_at.date()
                )

                data = by_day[str(day)]
                data["total"] += 1

                if state["status"] == "PENDING":
                    data["pending"] += 1

                elif state["status"] in {
                    "WIN",
                    "LOSS",
                }:
                    data["settled"] += 1
                    data["profit"] += (
                        state["profit"]
                    )

                    if (
                        state["status"]
                        == "WIN"
                    ):
                        data["wins"] += 1

            if by_day:
                self.stdout.write("")
                self.stdout.write(
                    "BY LOCAL MATCH DAY"
                )

                for day in sorted(by_day):
                    data = by_day[day]

                    daily_roi = (
                        100.0
                        * data["profit"]
                        / data["settled"]
                        if data["settled"]
                        else None
                    )

                    daily_hit = (
                        100.0
                        * data["wins"]
                        / data["settled"]
                        if data["settled"]
                        else None
                    )

                    line = (
                        f"  {day} | "
                        f"total={data['total']} "
                        f"pending="
                        f"{data['pending']} "
                        f"settled="
                        f"{data['settled']}"
                    )

                    if daily_roi is not None:
                        line += (
                            f" wins="
                            f"{data['wins']} "
                            f"hit="
                            f"{daily_hit:.2f}% "
                            f"profit="
                            f"{data['profit']:+.2f}u "
                            f"ROI="
                            f"{daily_roi:+.2f}%"
                        )

                    self.stdout.write(line)

            if recent_limit:
                self.stdout.write("")
                self.stdout.write(
                    "RECENT PICKS"
                )

                for row in rows[
                    -recent_limit:
                ]:
                    pick = row["pick"]
                    state = row["state"]
                    legs = state["legs"]

                    leg_text = " + ".join(
                        (
                            f"s"
                            f"{leg.prediction_snapshot_id}"
                            f" "
                            f"{leg.selected_outcome}"
                            f"@"
                            f"{leg.bookmaker_odds:.2f}"
                        )
                        for leg in legs
                    )

                    self.stdout.write(
                        f"  id={pick.id} | "
                        f"{state['status']:<7} | "
                        f"odds="
                        f"{pick.combined_odds:.3f} | "
                        f"{leg_text}"
                    )

            self.stdout.write("")
