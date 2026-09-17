from statistics import mean

from django.core.management.base import BaseCommand

from predictions.models import (
    MagicscorePredictionSnapshot,
    OfficialPick,
)


def percentage(value):
    if value is None:
        return "N/A"
    return f"{100.0 * value:.2f}%"


class Command(BaseCommand):
    help = "Report prospective Official Magicscore Pick performance"

    def handle(self, *args, **options):
        picks = (
            OfficialPick.objects
            .select_related("prediction_snapshot")
            .order_by("selected_at")
        )

        total = picks.count()

        pending = 0
        settled = 0
        void = 0
        won = 0
        lost = 0
        profit = 0.0
        odds = []

        for pick in picks:
            snapshot = pick.prediction_snapshot
            odds.append(pick.bookmaker_odds)

            if (
                snapshot.settlement_status
                == MagicscorePredictionSnapshot
                .SettlementStatus
                .PENDING
            ):
                pending += 1
                continue

            if (
                snapshot.settlement_status
                == MagicscorePredictionSnapshot
                .SettlementStatus
                .VOID
            ):
                void += 1
                continue

            if (
                snapshot.settlement_status
                == MagicscorePredictionSnapshot
                .SettlementStatus
                .SETTLED
            ):
                settled += 1

                if snapshot.correct is True:
                    won += 1
                    profit += pick.bookmaker_odds - 1.0
                elif snapshot.correct is False:
                    lost += 1
                    profit -= 1.0

        accuracy = (
            won / settled
            if settled
            else None
        )

        resolved = settled + void

        roi = (
            profit / resolved
            if resolved
            else None
        )

        avg_odds = mean(odds) if odds else None

        self.stdout.write(f"total picks: {total}")
        self.stdout.write(f"pending: {pending}")
        self.stdout.write(f"settled: {settled}")
        self.stdout.write(f"void: {void}")
        self.stdout.write(f"won: {won}")
        self.stdout.write(f"lost: {lost}")
        self.stdout.write(
            f"accuracy: {percentage(accuracy)}"
        )
        self.stdout.write(
            "average odds: "
            + (
                f"{avg_odds:.3f}"
                if avg_odds is not None
                else "N/A"
            )
        )
        self.stdout.write(f"flat-stake profit: {profit:+.3f}u")
        self.stdout.write(f"ROI: {percentage(roi)}")
