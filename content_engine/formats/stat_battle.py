"""Leakage-auditable Stat Battle format definition."""

from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
import math

from content_engine.formats.base import ContentFormatDefinition
from content_engine.rendering.models import RenderStatBattle, RenderStatMetric


METRICS = (
    ("points_per_match", "POINTS PER MATCH", "decimal", False),
    ("goals_scored_per_match", "GOALS SCORED / MATCH", "decimal", False),
    ("goals_conceded_per_match", "GOALS CONCEDED / MATCH", "decimal", True),
    ("win_rate", "WIN RATE", "percent", False),
)


def _positive_int(value, name):
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{name} must be a positive integer.")
    return value


def _number(value, name):
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value < 0
    ):
        raise ValueError(f"{name} must be a finite non-negative number.")
    return float(value)


def _kickoff(value):
    if not isinstance(value, str):
        raise ValueError("Stat Battle source kickoff must be ISO text.")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("Stat Battle source kickoff must be valid ISO text.") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("Stat Battle source kickoff must be timezone-aware.")
    return parsed


def _rounded(value):
    return float(Decimal(str(value)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def _expected_metrics(history):
    count = len(history)
    return {
        "points_per_match": _rounded(sum(item["points"] for item in history) / count),
        "goals_scored_per_match": _rounded(
            sum(item["goals_for"] for item in history) / count
        ),
        "goals_conceded_per_match": _rounded(
            sum(item["goals_against"] for item in history) / count
        ),
        "win_rate": _rounded(sum(item["points"] == 3 for item in history) * 100 / count),
    }


def validate_payload(payload, *, match, signals, content_item=None):
    namespace = payload.get("stat_battle")
    if not isinstance(namespace, dict):
        raise ValueError("Stat Battle requires stat_battle data.")
    window = _positive_int(namespace.get("window"), "stat_battle.window")
    if window != 5:
        raise ValueError("Stat Battle v1 requires a last-five window.")
    target_kickoff = _kickoff(match.kickoff_at)
    target_id = payload.get("match", {}).get("id")
    sample_sizes = {}
    histories = {}
    for side in ("home", "away"):
        history = namespace.get("history", {}).get(side)
        if not isinstance(history, list):
            raise ValueError(f"stat_battle.history.{side} must be a list.")
        if not 3 <= len(history) <= window:
            raise ValueError("Stat Battle requires 3..5 completed matches per team.")
        seen = set()
        for source in history:
            if not isinstance(source, dict):
                raise ValueError("Stat Battle history entries must be objects.")
            source_id = _positive_int(source.get("match_id"), "source match_id")
            if source_id == target_id or source_id in seen:
                raise ValueError("Stat Battle history cannot include target/duplicate matches.")
            seen.add(source_id)
            if _kickoff(source.get("kickoff_at")) >= target_kickoff:
                raise ValueError("Stat Battle history must be strictly before target kickoff.")
            if source.get("status") != "finished":
                raise ValueError("Stat Battle history must contain finished matches only.")
            for field in ("goals_for", "goals_against", "points"):
                value = source.get(field)
                if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                    raise ValueError(f"Stat Battle {field} must be a non-negative integer.")
            if source["points"] not in {0, 1, 3}:
                raise ValueError("Stat Battle points must be 0, 1, or 3.")
        sample_sizes[side] = len(history)
        histories[side] = history
    declared_sample = namespace.get("sample_size")
    if (
        not isinstance(declared_sample, dict)
        or declared_sample.get("home") != sample_sizes["home"]
        or declared_sample.get("away") != sample_sizes["away"]
    ):
        raise ValueError("Stat Battle sample_size must match its source histories.")

    raw_metrics = namespace.get("metrics")
    if not isinstance(raw_metrics, list) or len(raw_metrics) != len(METRICS):
        raise ValueError("Stat Battle requires the fixed four v1 metrics.")
    metrics = []
    expected_values = {
        side: _expected_metrics(history) for side, history in histories.items()
    }
    for raw, expected in zip(raw_metrics, METRICS):
        if not isinstance(raw, dict) or raw.get("key") != expected[0]:
            raise ValueError("Stat Battle metric order/schema is invalid.")
        if raw.get("label") != expected[1] or raw.get("unit") != expected[2]:
            raise ValueError("Stat Battle metric presentation metadata is invalid.")
        if raw.get("lower_is_better") is not expected[3]:
            raise ValueError("Stat Battle lower-is-better metadata is invalid.")
        home_value = _number(raw.get("home"), f"{expected[0]}.home")
        away_value = _number(raw.get("away"), f"{expected[0]}.away")
        if (
            home_value != expected_values["home"][expected[0]]
            or away_value != expected_values["away"][expected[0]]
        ):
            raise ValueError("Stat Battle metrics must match their source results.")
        metrics.append(
            RenderStatMetric(
                key=expected[0],
                label=expected[1],
                home_value=home_value,
                away_value=away_value,
                unit=expected[2],
                lower_is_better=expected[3],
            )
        )
    return RenderStatBattle(window, sample_sizes["home"], sample_sizes["away"], tuple(metrics))


def build_scene_plan(content):
    from content_engine.rendering.scenes import build_stat_battle_timeline

    return build_stat_battle_timeline(content)


def build_narration_plan(content_item, content, timeline, *, presentation_timezone):
    from content_engine.audio.narration import build_stat_battle_narration_plan

    return build_stat_battle_narration_plan(
        content_item,
        content,
        timeline,
        presentation_timezone=presentation_timezone,
    )


DEFINITION = ContentFormatDefinition(
    content_type="stat_battle",
    display_name="Stat Battle",
    lifecycle="pre_match",
    payload_validator=validate_payload,
    scene_plan_builder=build_scene_plan,
    narration_plan_builder=build_narration_plan,
)
