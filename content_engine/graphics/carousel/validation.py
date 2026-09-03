"""Fail-closed Weekend Radar carousel validation from persisted content only."""

import unicodedata

from content_engine.graphics.carousel.models import (
    RoundResultsCarouselContent,
    WeekendRadarCarouselContent,
)
from content_engine.graphics.validation import GRAPHIC_COMPATIBLE_STATUSES
from content_engine.models import ContentItem
from content_engine.rendering.validation import RenderInputError, validate_content_item


class CarouselInputError(ValueError):
    pass


def _display_text(value, name):
    if not isinstance(value, str) or not value.strip():
        raise CarouselInputError(f"{name} must be non-empty text.")
    if any(unicodedata.category(character) in {"Cc", "Cs"} for character in value):
        raise CarouselInputError(f"{name} contains forbidden control characters.")
    return value.strip()


def validate_weekend_radar_carousel(content_item, *, presentation_context=None):
    if not isinstance(content_item, ContentItem) or content_item.pk is None:
        raise CarouselInputError("A persisted ContentItem is required.")
    if content_item.content_type != ContentItem.ContentType.WEEKEND_RADAR:
        raise CarouselInputError(
            f"Static carousels do not support content format {content_item.content_type!r}."
        )
    if content_item.prediction_snapshot_id is not None:
        raise CarouselInputError(
            "Weekend Radar collection provenance must use per-match snapshots only."
        )
    try:
        rendered = validate_content_item(
            content_item,
            presentation_context=presentation_context,
            allowed_statuses=GRAPHIC_COMPATIBLE_STATUSES,
        )
    except RenderInputError as exc:
        raise CarouselInputError(str(exc)) from exc
    radar = rendered.format_data
    content_key = _display_text(content_item.content_key, "ContentItem.content_key")
    cta = _display_text(rendered.cta, "cta.text")
    for fixture in radar.matches:
        _display_text(fixture.home_team, f"rank #{fixture.rank} home_team")
        _display_text(fixture.away_team, f"rank #{fixture.rank} away_team")
        _display_text(fixture.tournament, f"rank #{fixture.rank} tournament")
        _display_text(fixture.kickoff_display, f"rank #{fixture.rank} kickoff")
        if fixture.signal_label is not None:
            _display_text(fixture.signal_label, f"rank #{fixture.rank} signal")
    return WeekendRadarCarouselContent(
        content_item_id=content_item.pk,
        content_key=content_key,
        timezone=radar.timezone,
        weekend_start=radar.weekend_start,
        weekend_end=radar.weekend_end,
        matches=radar.matches,
        cta=cta,
    )


def validate_round_results_carousel(content_item, *, presentation_context=None):
    """Validate persisted Round in 60 facts without selecting or recalculating them."""

    if not isinstance(content_item, ContentItem) or content_item.pk is None:
        raise CarouselInputError("A persisted ContentItem is required.")
    if content_item.content_type != ContentItem.ContentType.ROUND_IN_60:
        raise CarouselInputError(
            f"Static carousels do not support content format {content_item.content_type!r}."
        )
    try:
        rendered = validate_content_item(
            content_item,
            presentation_context=presentation_context,
            allowed_statuses=GRAPHIC_COMPATIBLE_STATUSES,
        )
    except RenderInputError as exc:
        raise CarouselInputError(str(exc)) from exc
    facts = rendered.format_data
    content_key = _display_text(content_item.content_key, "ContentItem.content_key")
    cta = _display_text(rendered.cta, "cta.text")
    _display_text(facts.tournament, "round_in_60.tournament.name")
    _display_text(facts.season, "round_in_60.season.name")
    for result in facts.result_matches:
        _display_text(result.home_team, f"result #{result.position} home_team")
        _display_text(result.away_team, f"result #{result.position} away_team")
        _display_text(result.kickoff_at, f"result #{result.position} kickoff")
    return RoundResultsCarouselContent(
        content_item_id=content_item.pk,
        content_key=content_key,
        facts=facts,
        cta=cta,
    )
