"""Fail-closed validation of persisted content for static graphics."""

import math
import unicodedata

from content_engine.graphics.models import (
    MatchPreviewCardContent,
    MatchPreviewFact,
    PredictionCardContent,
)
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


def _section_fact_value(section, *, name):
    facts = section.get("facts")
    if not isinstance(facts, list):
        raise GraphicInputError("narrative section facts must be a list.")
    values = []
    for fact in facts:
        fact = _object(fact, "narrative section fact")
        fact_name = _text(fact.get("name"), "narrative section fact name")
        fact_value = _text(fact.get("value"), "narrative section fact value")
        if fact_name == name:
            values.append(fact_value)
    if len(values) != 1:
        raise GraphicInputError(
            f"narrative section must contain exactly one {name!r} fact."
        )
    return values[0]


def validate_match_preview_card(content_item, *, presentation_context=None):
    if not isinstance(content_item, ContentItem) or content_item.pk is None:
        raise GraphicInputError("A persisted ContentItem is required.")
    if content_item.status not in GRAPHIC_COMPATIBLE_STATUSES:
        raise GraphicInputError(
            "ContentItem status is not valid for static graphic rendering."
        )
    if content_item.content_type != ContentItem.ContentType.MATCH_PREVIEW:
        raise UnsupportedGraphicFormat(
            f"Static graphics do not support content format {content_item.content_type!r}."
        )
    if content_item.payload_version != CONTENT_PAYLOAD_VERSION:
        raise GraphicInputError(
            f"Unsupported payload version {content_item.payload_version!r}."
        )
    if content_item.primary_match_id is None:
        raise GraphicInputError("Match Preview Card requires pinned Match provenance.")
    if (
        content_item.prediction_snapshot_id is not None
        and content_item.prediction_snapshot.match_id != content_item.primary_match_id
    ):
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

    narrative = _object(payload.get("narrative"), "narrative")
    sections = narrative.get("sections")
    if not isinstance(sections, list):
        raise GraphicInputError("narrative.sections must be a list.")
    by_kind = {}
    for raw_section in sections:
        section = _object(raw_section, "narrative section")
        kind = _text(section.get("kind"), "narrative section kind")
        if kind in {"context", "primary_signal"} and kind not in by_kind:
            by_kind[kind] = section

    context = by_kind.get("context")
    if context is None:
        raise GraphicInputError("Match Preview requires its persisted context section.")
    context_text = _text(context.get("text"), "context section text")
    if _section_fact_value(context, name="tournament") != competition:
        raise GraphicInputError(
            "Context tournament fact must match the persisted match tournament."
        )
    preview_facts = [MatchPreviewFact("context", "MATCH CONTEXT", context_text)]

    prediction_snapshot_id = None
    prediction = payload.get("prediction")
    if prediction is not None:
        prediction = _object(prediction, "prediction")
        if content_item.prediction_snapshot_id is None:
            raise GraphicInputError(
                "Payload prediction requires pinned PredictionSnapshot provenance."
            )
        prediction_snapshot_id = _positive_id(
            prediction.get("snapshot_id"), "prediction.snapshot_id"
        )
        if prediction_snapshot_id != content_item.prediction_snapshot_id:
            raise GraphicInputError(
                "Payload prediction snapshot must match ContentItem provenance."
            )
        signals = prediction.get("signals")
        if not isinstance(signals, list) or len(signals) != 1:
            raise GraphicInputError(
                "Match Preview prediction.signals must contain exactly one stored signal."
            )
        primary = _object(signals[0], "primary prediction signal")
        _text(primary.get("market"), "primary prediction market")
        signal_label = _text(primary.get("label"), "primary prediction label")
        _probability(primary.get("probability"))
        signal_section = by_kind.get("primary_signal")
        if signal_section is None:
            raise GraphicInputError(
                "Pinned Match Preview prediction requires its persisted primary_signal section."
            )
        if _section_fact_value(
            signal_section, name="prediction_signal"
        ) != signal_label:
            raise GraphicInputError(
                "Primary signal narrative fact must match the pinned stored signal."
            )
        preview_facts.append(
            MatchPreviewFact(
                "primary_signal",
                "MODEL SIGNAL",
                _text(signal_section.get("text"), "primary signal section text"),
            )
        )
    elif content_item.prediction_snapshot_id is not None:
        raise GraphicInputError(
            "Pinned PredictionSnapshot requires a stored payload prediction."
        )
    elif "primary_signal" in by_kind:
        raise GraphicInputError(
            "Primary signal narrative requires pinned prediction provenance."
        )

    cta = _object(payload.get("cta"), "cta")
    cta_text = _text(cta.get("text"), "cta.text")
    displayed_text = (
        home_team,
        away_team,
        competition,
        cta_text,
        *(fact.text for fact in preview_facts),
    )
    if any(
        phrase in text.casefold()
        for text in displayed_text
        for phrase in _CERTAINTY_LANGUAGE
    ):
        raise GraphicInputError("Graphic text contains prohibited certainty language.")

    canonical_match = content_item.primary_match
    return MatchPreviewCardContent(
        content_item_id=content_item.pk,
        content_key=_text(content_item.content_key, "ContentItem.content_key"),
        prediction_snapshot_id=prediction_snapshot_id,
        home_team_id=canonical_match.home_team_id,
        away_team_id=canonical_match.away_team_id,
        home_team=home_team,
        away_team=away_team,
        competition=competition,
        kickoff_display=kickoff_display,
        preview_facts=tuple(preview_facts),
        cta=cta_text,
    )
