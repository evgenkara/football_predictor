from dataclasses import dataclass

from django.core.exceptions import ValidationError
from django.db import transaction

from content_engine.models import (
    ContentItem,
    ContentMatchProvenance,
    ContentRender,
    CarouselRender,
    GraphicRender,
)
from football.models import Match
from predictions.models import PredictionSnapshot


@dataclass(frozen=True, slots=True)
class MatchProvenanceInput:
    """Immutable caller input; list order becomes persisted position order."""

    match: Match
    prediction_snapshot: PredictionSnapshot | None = None


def validate_prediction_snapshot_provenance(
    match,
    prediction_snapshot,
    *,
    require_pre_kickoff_snapshot=False,
):
    """Validate one optional, persisted snapshot against its canonical match."""

    if not isinstance(match, Match) or match.pk is None or match._state.adding:
        raise ValidationError("A persisted canonical football.Match is required.")
    stored_match = Match.objects.filter(pk=match.pk).only("id", "start_timestamp").first()
    if stored_match is None:
        raise ValidationError("The canonical football.Match is no longer persisted.")
    if prediction_snapshot is None:
        return
    if (
        not isinstance(prediction_snapshot, PredictionSnapshot)
        or prediction_snapshot.pk is None
        or prediction_snapshot._state.adding
    ):
        raise ValidationError("A persisted PredictionSnapshot is required.")
    stored_snapshot = (
        PredictionSnapshot.objects.filter(pk=prediction_snapshot.pk)
        .only("id", "match_id", "created_at")
        .first()
    )
    if stored_snapshot is None:
        raise ValidationError("The PredictionSnapshot is no longer persisted.")
    _validate_reloaded_prediction_snapshot_provenance(
        stored_match,
        stored_snapshot,
        require_pre_kickoff_snapshot=require_pre_kickoff_snapshot,
    )


def _validate_reloaded_prediction_snapshot_provenance(
    match,
    prediction_snapshot,
    *,
    require_pre_kickoff_snapshot,
):
    if prediction_snapshot is None:
        return
    if prediction_snapshot.match_id != match.pk:
        raise ValidationError(
            "Prediction snapshot must belong to the same canonical match."
        )
    if (
        require_pre_kickoff_snapshot
        and prediction_snapshot.created_at >= match.start_timestamp
    ):
        raise ValidationError(
            "Prediction snapshot must have been persisted before match kickoff."
        )


def _validate_and_reload_entries(entries, *, require_pre_kickoff_snapshot):
    normalized_inputs = tuple(entries)
    if not normalized_inputs:
        raise ValidationError("At least one match provenance entry is required.")

    match_ids = []
    snapshot_ids = []
    for entry in normalized_inputs:
        if not isinstance(entry, MatchProvenanceInput):
            raise ValidationError("entries must contain MatchProvenanceInput values.")
        if (
            not isinstance(entry.match, Match)
            or entry.match.pk is None
            or entry.match._state.adding
        ):
            raise ValidationError("Each entry requires a persisted canonical football.Match.")
        match_ids.append(entry.match.pk)
        if entry.prediction_snapshot is not None:
            if (
                not isinstance(entry.prediction_snapshot, PredictionSnapshot)
                or entry.prediction_snapshot.pk is None
                or entry.prediction_snapshot._state.adding
            ):
                raise ValidationError(
                    "Each prediction snapshot must be a persisted PredictionSnapshot."
                )
            snapshot_ids.append(entry.prediction_snapshot.pk)

    if len(set(match_ids)) != len(match_ids):
        raise ValidationError("A ContentItem cannot reference the same Match twice.")

    matches = Match.objects.select_for_update().in_bulk(match_ids)
    if len(matches) != len(match_ids):
        raise ValidationError("Every provenance Match must still be persisted.")
    snapshots = PredictionSnapshot.objects.select_for_update().in_bulk(snapshot_ids)
    if len(snapshots) != len(set(snapshot_ids)):
        raise ValidationError("Every provenance PredictionSnapshot must still be persisted.")

    reloaded = []
    for entry in normalized_inputs:
        match = matches[entry.match.pk]
        snapshot = (
            snapshots[entry.prediction_snapshot.pk]
            if entry.prediction_snapshot is not None
            else None
        )
        _validate_reloaded_prediction_snapshot_provenance(
            match,
            snapshot,
            require_pre_kickoff_snapshot=require_pre_kickoff_snapshot,
        )
        reloaded.append((match, snapshot))
    return tuple(reloaded)


def _provenance_is_locked(content_item):
    return (
        content_item.status in ContentItem._PROVENANCE_LOCKED_STATUSES
        or ContentRender.objects.filter(content_item=content_item).exists()
        or GraphicRender.objects.filter(content_item=content_item).exists()
        or CarouselRender.objects.filter(content_item=content_item).exists()
    )


@transaction.atomic
def attach_match_provenance(
    content_item,
    entries,
    *,
    require_pre_kickoff_snapshot=False,
):
    """Atomically set one content item's complete, explicitly ordered provenance."""

    if not isinstance(content_item, ContentItem) or content_item.pk is None:
        raise ValidationError("A persisted ContentItem is required.")
    stored_item = ContentItem.objects.select_for_update().filter(pk=content_item.pk).first()
    if stored_item is None:
        raise ValidationError("The ContentItem is no longer persisted.")

    reloaded_entries = _validate_and_reload_entries(
        entries,
        require_pre_kickoff_snapshot=require_pre_kickoff_snapshot,
    )
    existing = tuple(
        ContentMatchProvenance.objects.select_for_update()
        .filter(content_item=stored_item)
        .order_by("position", "id")
    )
    existing_identity = tuple(
        (row.position, row.match_id, row.prediction_snapshot_id) for row in existing
    )
    requested_identity = tuple(
        (position, match.pk, snapshot.pk if snapshot is not None else None)
        for position, (match, snapshot) in enumerate(reloaded_entries)
    )
    if existing_identity == requested_identity:
        return existing
    if _provenance_is_locked(stored_item):
        raise ValidationError(
            "Match provenance cannot change after rendering has begun."
        )

    ContentMatchProvenance.objects.filter(content_item=stored_item).delete()
    return tuple(
        ContentMatchProvenance.objects.bulk_create(
            [
                ContentMatchProvenance(
                    content_item=stored_item,
                    match=match,
                    position=position,
                    prediction_snapshot=snapshot,
                )
                for position, (match, snapshot) in enumerate(reloaded_entries)
            ]
        )
    )


@transaction.atomic
def clear_match_provenance(content_item):
    """Remove editable provenance while preserving the rendered-history boundary."""

    if not isinstance(content_item, ContentItem) or content_item.pk is None:
        raise ValidationError("A persisted ContentItem is required.")
    stored_item = ContentItem.objects.select_for_update().filter(pk=content_item.pk).first()
    if stored_item is None:
        raise ValidationError("The ContentItem is no longer persisted.")
    rows = ContentMatchProvenance.objects.select_for_update().filter(
        content_item=stored_item
    )
    if not rows.exists():
        return 0
    if _provenance_is_locked(stored_item):
        raise ValidationError(
            "Match provenance cannot be deleted after rendering has begun."
        )
    deleted, _ = rows.delete()
    return deleted


def ordered_match_provenance(content_item):
    """Return source rows in explicit order with all obvious render facts loaded."""

    if not isinstance(content_item, ContentItem) or content_item.pk is None:
        raise ValidationError("A persisted ContentItem is required.")
    return (
        ContentMatchProvenance.objects.filter(content_item=content_item)
        .select_related(
            "match",
            "match__home_team",
            "match__away_team",
            "match__tournament",
            "match__season",
            "prediction_snapshot",
        )
        .order_by("position", "id")
    )
