"""Settle completed Magicscore v0.9.1 prospective predictions."""

from django.core.management.base import BaseCommand
from django.utils import timezone

from predictions.models import MagicscorePredictionSnapshot
from predictions.services.magicscore_v091.constants import MODEL_VERSION


VOID_STATUSES = {
    "awarded",
    "walkover",
    "abandoned",
    "abd",
    "canc",
    "cancelled",
    "canceled",
}
SETTLEMENT_FIELDS = (
    "settled",
    "settlement_status",
    "actual_outcome",
    "correct",
    "home_score",
    "away_score",
    "settled_at",
)


class Command(BaseCommand):
    help = "Settle finished or void Magicscore v0.9.1 predictions"

    def add_arguments(self, parser):
        parser.add_argument("--model-version", default=MODEL_VERSION)

    def handle(self, *args, **options):
        settled_count = 0
        void_count = 0
        snapshots = MagicscorePredictionSnapshot.objects.filter(
            model_version=options["model_version"],
            settled=False,
        ).select_related("match")
        for snapshot in snapshots.iterator():
            match = snapshot.match
            status = (match.status or "").strip().lower()
            now = timezone.now()
            if status in VOID_STATUSES:
                snapshot.settled = True
                snapshot.settlement_status = snapshot.SettlementStatus.VOID
                snapshot.actual_outcome = ""
                snapshot.correct = None
                snapshot.home_score = match.home_score
                snapshot.away_score = match.away_score
                snapshot.settled_at = now
                snapshot.save(update_fields=SETTLEMENT_FIELDS)
                void_count += 1
            elif (
                status == "finished"
                and match.home_score is not None
                and match.away_score is not None
            ):
                if match.home_score > match.away_score:
                    actual_outcome = snapshot.Outcome.HOME
                elif match.home_score == match.away_score:
                    actual_outcome = snapshot.Outcome.DRAW
                else:
                    actual_outcome = snapshot.Outcome.AWAY
                snapshot.settled = True
                snapshot.settlement_status = snapshot.SettlementStatus.SETTLED
                snapshot.actual_outcome = actual_outcome
                snapshot.correct = snapshot.predicted_outcome == actual_outcome
                snapshot.home_score = match.home_score
                snapshot.away_score = match.away_score
                snapshot.settled_at = now
                snapshot.save(update_fields=SETTLEMENT_FIELDS)
                settled_count += 1
        self.stdout.write(f"SETTLED {settled_count}")
        self.stdout.write(f"VOID {void_count}")
