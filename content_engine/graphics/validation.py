"""Fail-closed validation of persisted content for static graphics."""

import math
import unicodedata

from content_engine.graphics.models import PredictionCardContent
from content_engine.models import CONTENT_PAYLOAD_VERSION, ContentItem
from content_engine.rendering.presentation import (
    PresentationError,
    RenderPresentationContext,
    format_kickoff,
)


class GraphicInputError(ValueError):
    pass


class UnsupportedGraphicFormat(GraphicInputError):
    pass


GRAPHIC_COMPATIBLE_STATUSES = frozenset(
    {
        ContentItem.Status.READY,
        ContentItem.Status.RENDERING,
        ContentItem.Status.RENDERED,
        ContentItem.Status.APPROVED,
        ContentItem.Status.QUEUED,
        ContentItem.Status.PUBLISHED,
    }
)

_CERTAINTY_LANGUAGE = ("guaranteed", "sure win", "100% safe")


def _object(value, name):
    if not isinstance(value, dict):
        raise GraphicInputError(f"{name} must be an object.")
    return value


def _text(value, name):
    if not isinstance(value, str) or not value.strip():
        raise GraphicInputError(f"{name} must be non-empty text.")
    if any(unicodedata.category(character) in {"Cc", "Cs"} for character in value):
        raise GraphicInputError(f"{name} contains forbidden control characters.")
    return value.strip()


def _positive_id(value, name):
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise GraphicInputError(f"{name} must be a positive canonical ID.")
    return value


def _probability(value):
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or not 0 <= value <= 1
    ):
        raise GraphicInputError(
            "Prediction probability must be a finite number in 0..1."
        )
    return float(value)


def validate_prediction_card(content_item, *, presentation_context=None):
    if not isinstance(content_item, ContentItem) or content_item.pk is None:
        raise GraphicInputError("A persisted ContentItem is required.")
    if content_item.status not in GRAPHIC_COMPATIBLE_STATUSES:
        raise GraphicInputError(
            "ContentItem status is not valid for static graphic rendering."
        )
    if content_item.content_type != ContentItem.ContentType.PREDICTION_OF_DAY:
        raise UnsupportedGraphicFormat(
            f"Static graphics do not support content format {content_item.content_type!r}."
        )
    if content_item.payload_version != CONTENT_PAYLOAD_VERSION:
        raise GraphicInputError(
            f"Unsupported payload version {content_item.payload_version!r}."
        )
    if content_item.primary_match_id is None or content_item.prediction_snapshot_id is None:
        raise GraphicInputError(
            "Prediction Card requires pinned Match and PredictionSnapshot provenance."
        )
    if content_item.prediction_snapshot.match_id != content_item.primary_match_id:
        raise GraphicInputError("Pinned prediction snapshot does not belong to the match.")

    payload = _object(content_item.structured_payload, "structured_payload")
    if payload.get("version") != CONTENT_PAYLOAD_VERSION:
        raise GraphicInputError("structured_payload.version must be 'content.v1'.")
    if payload.get("content_type") != content_item.content_type:
        raise GraphicInputError("Payload content_type must match ContentItem.content_type.")
    generator = _object(payload.get("generator"), "generator")
    _text(generator.get("name"), "generator.name")
    _text(generator.get("version"), "generator.version")

    match = _object(payload.get("match"), "match")
    if _positive_id(match.get("id"), "match.id") != content_item.primary_match_id:
        raise GraphicInputError("Payload match.id must match ContentItem.primary_match.")
    home_team = _text(match.get("home_team"), "match.home_team")
    away_team = _text(match.get("away_team"), "match.away_team")
    competition = _text(match.get("tournament"), "match.tournament")
    kickoff_at = _text(match.get("kickoff_at"), "match.kickoff_at")
    try:
        kickoff_display = format_kickoff(
            kickoff_at,
            presentation_context or RenderPresentationContext(),
        )
    except PresentationError as exc:
        raise GraphicInputError(str(exc)) from exc

    prediction = _object(payload.get("prediction"), "prediction")
    snapshot_id = _positive_id(prediction.get("snapshot_id"), "prediction.snapshot_id")
    if snapshot_id != content_item.prediction_snapshot_id:
        raise GraphicInputError(
            "Payload prediction snapshot must match ContentItem provenance."
        )
    signals = prediction.get("signals")
    if not isinstance(signals, list) or not signals:
        raise GraphicInputError("prediction.signals must be a non-empty list.")
    primary = _object(signals[0], "primary prediction signal")
    prediction_market = _text(primary.get("market"), "primary prediction market")
    prediction_label = _text(primary.get("label"), "primary prediction label")
    probability = _probability(primary.get("probability"))

    cta = _object(payload.get("cta"), "cta")
    cta_text = _text(cta.get("text"), "cta.text")
    displayed_text = (home_team, away_team, competition, prediction_label, cta_text)
    if any(
        phrase in text.casefold()
        for text in displayed_text
        for phrase in _CERTAINTY_LANGUAGE
    ):
        raise GraphicInputError("Graphic text contains prohibited certainty language.")

    canonical_match = content_item.primary_match
    return PredictionCardContent(
        content_item_id=content_item.pk,
        content_key=_text(content_item.content_key, "ContentItem.content_key"),
        prediction_snapshot_id=snapshot_id,
        home_team_id=canonical_match.home_team_id,
        away_team_id=canonical_match.away_team_id,
        home_team=home_team,
        away_team=away_team,
        competition=competition,
        kickoff_display=kickoff_display,
        prediction_market=prediction_market,
        prediction_label=prediction_label,
        probability=probability,
        cta=cta_text,
    )
