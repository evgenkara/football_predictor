"""Renderer-safe validation for the content.v1 presentation contract."""

import math

from content_engine.formats import UnsupportedContentFormat, get_content_format
from content_engine.models import CONTENT_PAYLOAD_VERSION, ContentItem
from content_engine.rendering.models import RenderContent, RenderMatch, RenderSignal
from content_engine.rendering.presentation import (
    PresentationError,
    RenderPresentationContext,
    format_kickoff,
)


class RenderInputError(Exception):
    """The ContentItem cannot safely be presented by the Magicscore renderer."""


def _object(value, name):
    if not isinstance(value, dict):
        raise RenderInputError(f"{name} must be an object.")
    return value


def _text(value, name):
    if not isinstance(value, str) or not value.strip():
        raise RenderInputError(f"{name} must be non-empty text.")
    return value.strip()


def _probability(value):
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value < 0
        or value > 1
    ):
        raise RenderInputError("Prediction probability must be a finite number in 0..1.")
    return float(value)


def _optional_team_id(value, name):
    if value is None:
        return None
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise RenderInputError(f"{name} must be a positive canonical ID.")
    return value


def _validate_weekend_radar_provenance(content_item, format_data):
    """Cross-check presentation JSON against authoritative ordered relations."""

    from content_engine.services.provenance import ordered_match_provenance

    rows = tuple(ordered_match_provenance(content_item))
    fixtures = format_data.matches
    if len(rows) != len(fixtures):
        raise RenderInputError(
            "Weekend Radar payload and relational provenance counts differ."
        )
    for position, (row, fixture) in enumerate(zip(rows, fixtures)):
        expected_snapshot_id = fixture.prediction_snapshot_id
        if (
            row.position != position
            or fixture.rank != position + 1
            or row.match_id != fixture.match_id
            or row.prediction_snapshot_id != expected_snapshot_id
        ):
            raise RenderInputError(
                "Weekend Radar payload order or source identity differs from provenance."
            )
        if (
            row.match.home_team_id != fixture.home_team_id
            or row.match.away_team_id != fixture.away_team_id
        ):
            raise RenderInputError(
                "Weekend Radar payload team identity differs from provenance."
            )
        if row.prediction_snapshot is not None and (
            row.prediction_snapshot.match_id != row.match_id
            or row.prediction_snapshot.created_at >= row.match.start_timestamp
        ):
            raise RenderInputError(
                "Weekend Radar pinned snapshot is not valid before kickoff."
            )


def _validate_round_in_60_provenance(content_item, format_data):
    """Cross-check every factual result against ordered canonical provenance."""

    from content_engine.services.provenance import ordered_match_provenance

    if content_item.prediction_snapshot_id is not None:
        raise RenderInputError("Round in 60 cannot reference a PredictionSnapshot.")
    rows = tuple(ordered_match_provenance(content_item))
    results = format_data.result_matches
    if len(rows) != len(results):
        raise RenderInputError(
            "Round in 60 payload and relational provenance counts differ."
        )
    for position, (row, result) in enumerate(zip(rows, results)):
        match = row.match
        if (
            row.position != position
            or result.position != position
            or row.match_id != result.match_id
            or row.prediction_snapshot_id is not None
        ):
            raise RenderInputError(
                "Round in 60 payload order or source identity differs from provenance."
            )
        if (
            match.tournament_id != format_data.tournament_id
            or match.season_id != format_data.season_id
            or match.round_number != format_data.round_number
            or match.home_team_id != result.home_team_id
            or match.away_team_id != result.away_team_id
            or match.home_score != result.home_score
            or match.away_score != result.away_score
        ):
            raise RenderInputError(
                "Round in 60 payload facts differ from canonical provenance."
            )


def validate_content_item(content_item, *, presentation_context=None, allowed_statuses=None):
    """Return only the presentation data needed downstream by the renderer."""

    if not isinstance(content_item, ContentItem) or content_item.pk is None:
        raise RenderInputError("A persisted ContentItem is required.")
    statuses = (
        frozenset((ContentItem.Status.READY,))
        if allowed_statuses is None
        else frozenset(allowed_statuses)
    )
    if content_item.status not in statuses:
        raise RenderInputError(
            "ContentItem status is not valid for this downstream render stage."
        )
    if content_item.payload_version != CONTENT_PAYLOAD_VERSION:
        raise RenderInputError(
            f"Unsupported payload version {content_item.payload_version!r}."
        )

    payload = _object(content_item.structured_payload, "structured_payload")
    if payload.get("version") != CONTENT_PAYLOAD_VERSION:
        raise RenderInputError("structured_payload.version must be 'content.v1'.")
    content_type = _text(payload.get("content_type"), "content_type")
    if content_type != content_item.content_type:
        raise RenderInputError("Payload content_type must match ContentItem.content_type.")
    generator = _object(payload.get("generator"), "generator")
    _text(generator.get("name"), "generator.name")
    _text(generator.get("version"), "generator.version")

    match = _object(payload.get("match"), "match")
    match_id = match.get("id")
    if isinstance(match_id, bool) or not isinstance(match_id, int) or match_id <= 0:
        raise RenderInputError("match.id must be a positive canonical ID.")
    if content_item.primary_match_id and match_id != content_item.primary_match_id:
        raise RenderInputError("Payload match.id must match ContentItem.primary_match.")
    kickoff_at = _text(match.get("kickoff_at"), "match.kickoff_at")
    try:
        kickoff_display = format_kickoff(
            kickoff_at,
            presentation_context or RenderPresentationContext(),
        )
    except PresentationError as exc:
        raise RenderInputError(str(exc)) from exc
    render_match = RenderMatch(
        home_team=_text(match.get("home_team"), "match.home_team"),
        away_team=_text(match.get("away_team"), "match.away_team"),
        tournament=_text(match.get("tournament"), "match.tournament"),
        kickoff_at=kickoff_at,
        kickoff_display=kickoff_display,
        home_team_id=_optional_team_id(match.get("home_team_id"), "match.home_team_id"),
        away_team_id=_optional_team_id(match.get("away_team_id"), "match.away_team_id"),
    )

    narrative = _object(payload.get("narrative"), "narrative")
    narrative_hook = _text(narrative.get("hook"), "narrative.hook")
    sections = narrative.get("sections")
    if not isinstance(sections, list):
        raise RenderInputError("narrative.sections must be a list.")
    context = ""
    for section in sections:
        section = _object(section, "narrative section")
        kind = _text(section.get("kind"), "narrative section kind")
        text = _text(section.get("text"), "narrative section text")
        if kind == "context" and not context:
            context = text

    cta = _object(payload.get("cta"), "cta")
    cta_text = _text(cta.get("text"), "cta.text")

    signals = []
    if "prediction" in payload:
        prediction = _object(payload["prediction"], "prediction")
        snapshot_id = prediction.get("snapshot_id")
        if (
            isinstance(snapshot_id, bool)
            or not isinstance(snapshot_id, int)
            or snapshot_id <= 0
        ):
            raise RenderInputError("prediction.snapshot_id must be a positive ID.")
        if (
            content_item.prediction_snapshot_id
            and snapshot_id != content_item.prediction_snapshot_id
        ):
            raise RenderInputError(
                "Payload prediction snapshot must match ContentItem provenance."
            )
        raw_signals = prediction.get("signals")
        if not isinstance(raw_signals, list) or not raw_signals:
            raise RenderInputError("prediction.signals must be a non-empty list.")
        for raw_signal in raw_signals:
            raw_signal = _object(raw_signal, "prediction signal")
            signals.append(
                RenderSignal(
                    label=_text(raw_signal.get("label"), "prediction signal label"),
                    probability=_probability(raw_signal.get("probability")),
                    team=(
                        _text(raw_signal.get("team"), "prediction signal team")
                        if raw_signal.get("team") is not None
                        else None
                    ),
                )
            )

    try:
        definition = get_content_format(content_type)
        format_data = definition.payload_validator(
            payload,
            match=render_match,
            signals=tuple(signals),
            content_item=content_item,
        )
    except (UnsupportedContentFormat, ValueError) as exc:
        raise RenderInputError(str(exc)) from exc

    if content_type == ContentItem.ContentType.WEEKEND_RADAR:
        _validate_weekend_radar_provenance(content_item, format_data)
    elif content_type == ContentItem.ContentType.ROUND_IN_60:
        _validate_round_in_60_provenance(content_item, format_data)

    return RenderContent(
        content_type=content_type,
        title=_text(content_item.title, "ContentItem.title"),
        hook=_text(content_item.hook, "ContentItem.hook") or narrative_hook,
        script_text=_text(content_item.script_text, "ContentItem.script_text"),
        match=render_match,
        context=context,
        cta=cta_text,
        signals=tuple(signals),
        format_data=format_data,
        language=content_item.language,
    )
