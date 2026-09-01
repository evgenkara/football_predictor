from django.core.exceptions import ValidationError

from content_engine.models import ContentItem
from football.models import Match
from predictions.services.snapshots import get_official_prediction_snapshot


class OfficialPredictionUnavailable(LookupError):
    """Raised when no published internal prediction exists for the match."""


_PAYLOAD_UNSET = object()


def create_content_item(
    *,
    content_key,
    content_type,
    status=ContentItem.Status.DRAFT,
    language="en",
    primary_match=None,
    prediction_snapshot=None,
    title="",
    hook="",
    script_text="",
    structured_payload=_PAYLOAD_UNSET,
    payload_version="content.v1",
):
    """Create a validated content item without deriving or replacing provenance."""

    item = ContentItem(
        content_key=content_key,
        content_type=content_type,
        status=status,
        language=language,
        primary_match=primary_match,
        prediction_snapshot=prediction_snapshot,
        title=title,
        hook=hook,
        script_text=script_text,
        structured_payload=(
            {} if structured_payload is _PAYLOAD_UNSET else structured_payload
        ),
        payload_version=payload_version,
    )
    item.save()
    return item


def create_prediction_backed_content_item(
    *,
    match,
    content_key,
    content_type,
    **content_fields,
):
    """Create content from the exact currently official persisted snapshot only."""

    if not isinstance(match, Match) or match.pk is None:
        raise ValidationError("A persisted canonical football.Match is required.")
    snapshot = get_official_prediction_snapshot(match)
    if snapshot is None:
        raise OfficialPredictionUnavailable(
            f"No official Magicscore prediction is available for match {match.pk}."
        )
    return create_content_item(
        content_key=content_key,
        content_type=content_type,
        primary_match=match,
        prediction_snapshot=snapshot,
        **content_fields,
    )
