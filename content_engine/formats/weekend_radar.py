"""Weekend Radar multi-match format definition."""

from datetime import timedelta, timezone
import math
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.conf import settings

from content_engine.formats.base import ContentFormatDefinition
from content_engine.rendering.models import RenderWeekendFixture, RenderWeekendRadar
from content_engine.rendering.presentation import (
    PresentationError,
    RenderPresentationContext,
    format_kickoff,
    parse_canonical_kickoff,
)


def _positive_id(value, name):
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{name} must be a positive canonical ID.")
    return value


def _text(value, name):
    if (
        not isinstance(value, str)
        or not value.strip()
        or "\n" in value
        or "\r" in value
    ):
        raise ValueError(f"{name} must be non-empty text.")
    return value.strip()


def _probability(value):
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or not 0 <= value <= 1
    ):
        raise ValueError("Weekend Radar signal probability must be in 0..1.")
    return float(value)


def validate_payload(payload, *, match, signals, content_item=None):
    data = payload.get("weekend_radar")
    if not isinstance(data, dict):
        raise ValueError("Weekend Radar payload namespace is required.")
    timezone_name = _text(data.get("timezone"), "weekend_radar.timezone")
    try:
        zone = ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError("Weekend Radar timezone must be a valid IANA name.") from exc
    if timezone_name != settings.CONTENT_PRESENTATION_TIMEZONE:
        raise ValueError("Weekend Radar timezone must match the configured policy.")
    try:
        start = parse_canonical_kickoff(data.get("weekend_start")).astimezone(
            timezone.utc
        )
        end = parse_canonical_kickoff(data.get("weekend_end")).astimezone(
            timezone.utc
        )
    except PresentationError as exc:
        raise ValueError(str(exc)) from exc
    if start >= end:
        raise ValueError("Weekend Radar window must have positive duration.")
    start_local = start.astimezone(zone)
    end_local = end.astimezone(zone)
    if not (
        start_local.weekday() == 4
        and (start_local.hour, start_local.minute, start_local.second) == (12, 0, 0)
        and end_local.weekday() == 0
        and (end_local.hour, end_local.minute, end_local.second) == (0, 0, 0)
        and end_local.date() == start_local.date() + timedelta(days=3)
    ):
        raise ValueError("Weekend Radar window must be Friday noon through Monday midnight.")
    raw_matches = data.get("matches")
    if not isinstance(raw_matches, list) or not 3 <= len(raw_matches) <= 5:
        raise ValueError("Weekend Radar requires three to five matches.")
    if [item.get("rank") for item in raw_matches if isinstance(item, dict)] != list(
        range(1, len(raw_matches) + 1)
    ):
        raise ValueError("Weekend Radar payload must be ordered rank #1 first.")
    result = []
    seen_matches = set()
    seen_teams = set()
    for raw in raw_matches:
        if not isinstance(raw, dict):
            raise ValueError("Weekend Radar match entries must be objects.")
        rank = raw["rank"]
        match_id = _positive_id(raw.get("match_id"), "match_id")
        home_team_id = _positive_id(raw.get("home_team_id"), "home_team_id")
        away_team_id = _positive_id(raw.get("away_team_id"), "away_team_id")
        if match_id in seen_matches or home_team_id in seen_teams or away_team_id in seen_teams:
            raise ValueError("Weekend Radar match and team identities must be unique.")
        if home_team_id == away_team_id:
            raise ValueError("Weekend Radar home and away teams must differ.")
        seen_matches.add(match_id)
        seen_teams.update((home_team_id, away_team_id))
        kickoff_text = _text(raw.get("kickoff"), "kickoff")
        try:
            kickoff = parse_canonical_kickoff(kickoff_text).astimezone(timezone.utc)
            kickoff_display = format_kickoff(
                kickoff_text, RenderPresentationContext(timezone_name)
            )
        except PresentationError as exc:
            raise ValueError(str(exc)) from exc
        if not start <= kickoff < end:
            raise ValueError("Weekend Radar kickoff is outside its weekend window.")
        snapshot_id = raw.get("prediction_snapshot_id")
        if snapshot_id is not None:
            _positive_id(snapshot_id, "prediction_snapshot_id")
        raw_signal = raw.get("optional_signal")
        signal_market = signal_label = None
        signal_probability = None
        if raw_signal is not None:
            if not isinstance(raw_signal, dict):
                raise ValueError("Weekend Radar optional_signal must be an object or null.")
            signal_market = _text(raw_signal.get("market"), "optional_signal.market")
            signal_label = _text(raw_signal.get("label"), "optional_signal.label")
            signal_probability = _probability(raw_signal.get("probability"))
            signal_snapshot_id = _positive_id(
                raw_signal.get("snapshot_id"), "optional_signal.snapshot_id"
            )
            if snapshot_id is None or signal_snapshot_id != snapshot_id:
                raise ValueError("Weekend Radar signal must reference its pinned snapshot.")
        _probability(raw.get("ranking_score"))
        ranking_factors = raw.get("ranking_factors")
        expected_factors = {
            "competition_priority", "one_x_two_uncertainty", "goals_interest",
            "prediction_strength", "prediction_available", "data_completeness",
        }
        if not isinstance(ranking_factors, dict) or set(ranking_factors) != expected_factors:
            raise ValueError("Weekend Radar ranking factors are malformed.")
        for value in ranking_factors.values():
            _probability(value)
        result.append(
            RenderWeekendFixture(
                rank=rank,
                match_id=match_id,
                home_team_id=home_team_id,
                away_team_id=away_team_id,
                home_team=_text(raw.get("home_team"), "home_team"),
                away_team=_text(raw.get("away_team"), "away_team"),
                tournament=_text(raw.get("tournament"), "tournament"),
                kickoff_at=kickoff_text,
                kickoff_display=kickoff_display,
                prediction_snapshot_id=snapshot_id,
                signal_market=signal_market,
                signal_label=signal_label,
                signal_probability=signal_probability,
            )
        )
    if result[0].match_id != payload.get("match", {}).get("id"):
        raise ValueError("Weekend Radar rank #1 must match the core content.v1 match.")
    return RenderWeekendRadar(
        timezone=timezone_name,
        weekend_start=data["weekend_start"],
        weekend_end=data["weekend_end"],
        matches=tuple(result),
    )


def build_scene_plan(content):
    from content_engine.rendering.scenes import build_weekend_radar_timeline

    return build_weekend_radar_timeline(content)


def build_narration_plan(content_item, content, timeline, *, presentation_timezone):
    from content_engine.audio.narration import build_weekend_radar_narration_plan

    return build_weekend_radar_narration_plan(
        content_item,
        content,
        timeline,
        presentation_timezone=presentation_timezone,
    )


DEFINITION = ContentFormatDefinition(
    content_type="weekend_radar",
    display_name="Weekend Radar",
    lifecycle="pre_match",
    payload_validator=validate_payload,
    scene_plan_builder=build_scene_plan,
    narration_plan_builder=build_narration_plan,
)
