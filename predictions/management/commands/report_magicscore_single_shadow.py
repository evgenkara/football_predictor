"""Report prospective Magicscore frozen single experiments."""

from collections import defaultdict
from statistics import mean
from zoneinfo import ZoneInfo

from django.core.management.base import BaseCommand

from predictions.models import (
    MagicscorePredictionSnapshot,
    MagicscoreSingleShadowPick,
)


TIMEZONE = ZoneInfo("Europe/Kyiv")

STRATEGIES = (
    (
        "SV6570",
        "single_1x2_shadow_065_070_v1",
    ),
    (
        "SV6570D",
        "single_1x2_shadow_065_070_draw027_v1",
    ),
)


def _state(pick):
    snapshot = pick.prediction_snapshot

    if (
        snapshot.settlement_status
        == MagicscorePredictionSnapshot
        .SettlementStatus
        .PENDING
    ):
        return {
            "status": "PENDING",
            "profit": None,
        }

    if (
        snapshot.settlement_status
        == MagicscorePredictionSnapshot
        .SettlementStatus
        .VOID
    ):
        return {
            "status": "VOID",
            "profit": None,
        }

    if (
        snapshot.settlement_status
        != MagicscorePredictionSnapshot
        .SettlementStatus
        .SETTLED
    ):
        return {
            "status": "INVALID",
            "profit": None,
        }

    if snapshot.correct is True:
        return {
            "status": "WIN",
            "profit":
                float(pick.bookmaker_odds)
                - 1.0,
        }

    return {
        "status": "LOSS",
        "profit": -1.0,
    }


class Command(BaseCommand):
    help = (
        "Report prospective frozen "
        "Magicscore single shadow experiments"
    )

    def handle(self, *args, **options):
        self.stdout.write(
            "MAGICSCORE SINGLE SHADOW REPORT"
        )
        self.stdout.write("=" * 120)
        self.stdout.write(
            "stake model: flat 1.00 unit per single"
        )
        self.stdout.write(
            "telegram delivery: DISABLED"
        )

        for name, version in STRATEGIES:
            picks = list(
                MagicscoreSingleShadowPick.objects
                .filter(
                    selection_version=version
                )
                .select_related(
                    "prediction_snapshot",
                )
                .order_by(
                    "qualified_at",
                    "id",
                )
            )

            rows = [
                (pick, _state(pick))
                for pick in picks
            ]

            settled = [
                (pick, state)
                for pick, state in rows
                if state["status"]
                in {"WIN", "LOSS"}
            ]

            pending = sum(
                state["status"] == "PENDING"
                for _, state in rows
            )

            void = sum(
                state["status"] == "VOID"
                for _, state in rows
            )

            invalid = sum(
                state["status"] == "INVALID"
                for _, state in rows
            )

            wins = sum(
                state["status"] == "WIN"
                for _, state in settled
            )

            losses = (
                len(settled) - wins
            )

            profit = sum(
                state["profit"]
                for _, state in settled
            )

            draw_losses = sum(
                state["status"] == "LOSS"
                and pick.prediction_snapshot.actual_outcome
                == "D"
                for pick, state in settled
            )

            opposite_losses = (
                losses - draw_losses
            )

            self.stdout.write("")
            self.stdout.write(
                "=" * 120
            )
            self.stdout.write(
                f"{name} | {version}"
            )
            self.stdout.write(
                "=" * 120
            )

            self.stdout.write(
                f"total: {len(rows)} | "
                f"pending: {pending} | "
                f"settled: {len(settled)} | "
                f"void: {void} | "
                f"invalid: {invalid}"
            )

            if not rows:
                continue

            self.stdout.write(
                f"avg confidence: "
                f"{mean(float(p.confidence) for p, _ in rows):.4f}"
            )

            self.stdout.write(
                f"avg odds: "
                f"{mean(float(p.bookmaker_odds) for p, _ in rows):.3f}"
            )

            self.stdout.write(
                f"avg model P(D): "
                f"{100 * mean(float(p.model_draw_probability) for p, _ in rows):.2f}%"
            )

            self.stdout.write(
                f"avg market P(D): "
                f"{100 * mean(float(p.market_draw_probability) for p, _ in rows):.2f}%"
            )

            if settled:
                hit = (
                    100.0
                    * wins
                    / len(settled)
                )

                roi = (
                    100.0
                    * profit
                    / len(settled)
                )

                self.stdout.write(
                    f"wins: {wins} | "
                    f"losses: {losses} | "
                    f"hit: {hit:.2f}%"
                )

                self.stdout.write(
                    f"draw losses: "
                    f"{draw_losses} | "
                    f"opposite-side losses: "
                    f"{opposite_losses}"
                )

                self.stdout.write(
                    f"profit: {profit:+.2f}u | "
                    f"ROI: {roi:+.2f}%"
                )

            by_day = defaultdict(
                lambda: {
                    "total": 0,
                    "settled": 0,
                    "wins": 0,
                    "draw_losses": 0,
                    "profit": 0.0,
                }
            )

            for pick, state in rows:
                day = (
                    pick.prediction_snapshot.kickoff
                    .astimezone(TIMEZONE)
                    .date()
                )

                data = by_day[day]
                data["total"] += 1

                if state["status"] in {
                    "WIN",
                    "LOSS",
                }:
                    data["settled"] += 1
                    data["profit"] += (
                        state["profit"]
                    )

                    if state["status"] == "WIN":
                        data["wins"] += 1

                    elif (
                        pick.prediction_snapshot
                        .actual_outcome == "D"
                    ):
                        data["draw_losses"] += 1

            if by_day:
                self.stdout.write(
                    "BY LOCAL MATCH DAY"
                )

                for day in sorted(by_day):
                    data = by_day[day]

                    if data["settled"]:
                        hit = (
                            100
                            * data["wins"]
                            / data["settled"]
                        )
                        roi = (
                            100
                            * data["profit"]
                            / data["settled"]
                        )

                        extra = (
                            f" hit={hit:.2f}% "
                            f"ROI={roi:+.2f}%"
                        )
                    else:
                        extra = ""

                    self.stdout.write(
                        f"  {day} | "
                        f"total={data['total']} "
                        f"settled={data['settled']} "
                        f"draw_losses="
                        f"{data['draw_losses']}"
                        f"{extra}"
                    )
