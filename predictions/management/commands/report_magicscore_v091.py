"""Report prospective Magicscore v0.9.1 prediction performance."""

from django.core.management.base import BaseCommand

from predictions.models import MagicscorePredictionSnapshot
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


def percentage(numerator, denominator):
    if denominator == 0:
        return "N/A"
    return f"{100.0 * numerator / denominator:.2f}%"


class Command(BaseCommand):
    help = "Report settled Magicscore v0.9.1 prospective prediction accuracy"

    def add_arguments(self, parser):
        parser.add_argument("--model-version", default=MODEL_VERSION)

    def handle(self, *args, **options):
        snapshots = MagicscorePredictionSnapshot.objects.filter(
            model_version=options["model_version"]
        )
        settled = snapshots.filter(
            settlement_status=MagicscorePredictionSnapshot.SettlementStatus.SETTLED
        )
        settled_n = settled.count()

        self.stdout.write(f"total snapshots: {snapshots.count()}")
        self.stdout.write(
            "pending: "
            + str(snapshots.filter(
                settlement_status=MagicscorePredictionSnapshot.SettlementStatus.PENDING
            ).count())
        )
        self.stdout.write(f"settled: {settled_n}")
        self.stdout.write(
            "void: "
            + str(snapshots.filter(
                settlement_status=MagicscorePredictionSnapshot.SettlementStatus.VOID
            ).count())
        )
        self._write_group("overall settled", settled, settled_n)

        high_confidence = settled.filter(high_confidence=True)
        self._write_group(
            "high-confidence settled", high_confidence, settled_n, include_coverage=True
        )
        self._write_group("non-HC", settled.filter(high_confidence=False), settled_n)

        self.stdout.write("confidence buckets:")
        for threshold, threshold_label in BUCKETS:
            bucket = settled.filter(confidence__gte=threshold)
            self._write_group(
                f">= {threshold_label}", bucket, settled_n, include_coverage=True
            )

    def _write_group(self, label, queryset, settled_n, include_coverage=False):
        count = queryset.count()
        correct = queryset.filter(correct=True).count()
        fields = [f"N={count}"]
        if include_coverage:
            fields.append(f"coverage={percentage(count, settled_n)}")
        fields.append(f"accuracy={percentage(correct, count)}")
        self.stdout.write(f"{label}: " + " ".join(fields))
