"""Shared product-facing prediction and Official Pick selection helpers."""

from collections.abc import Iterable

from django.db.models import F

from predictions.models import MagicscorePredictionSnapshot, OfficialPick
from predictions.services.product_sync import MODEL_VERSION, SNAPSHOT_LABEL


OFFICIAL_PICK_VERSIONS = (
    OfficialPick.SELECTION_VERSION_V2,
    OfficialPick.SELECTION_VERSION_V1,
)
OFFICIAL_PICK_VERSION_PRIORITY = {
    version: priority
    for priority, version in enumerate(reversed(OFFICIAL_PICK_VERSIONS), 1)
}


def product_prediction_queryset():
    return (
        MagicscorePredictionSnapshot.objects
        .filter(
            model_version=MODEL_VERSION,
            snapshot_label__iexact=SNAPSHOT_LABEL,
            # A rescheduled fixture invalidates the old probability vector.
            # Keep historical snapshots for settlement, but do not serve them.
            kickoff=F("match__start_timestamp"),
        )
        .order_by("-generated_at", "-pk")
    )


def product_official_pick_queryset():
    return (
        OfficialPick.objects
        .filter(
            selection_version__in=OFFICIAL_PICK_VERSIONS,
            # A postponed match invalidates the frozen prediction AND odds.
            # Do not expose historical selections as current product picks.
            prediction_snapshot__match_id=F("match_id"),
            prediction_snapshot__kickoff=F("match__start_timestamp"),
            odds_snapshot__match_id=F("match_id"),
            odds_snapshot__kickoff=F("match__start_timestamp"),
        )
        .select_related("prediction_snapshot", "odds_snapshot")
        .order_by("-selected_at", "-pk")
    )


def canonical_official_pick(picks: Iterable[OfficialPick]):
    """Choose the newest supported product version with stable tie-breaking."""

    return max(
        picks,
        key=lambda pick: (
            OFFICIAL_PICK_VERSION_PRIORITY[pick.selection_version],
            pick.selected_at,
            pick.pk,
        ),
        default=None,
    )
