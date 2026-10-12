"""First-class Match Preview format definition."""

from content_engine.formats.base import ContentFormatDefinition


def validate_payload(payload, *, match, signals, content_item=None):
    narrative = payload.get("narrative", {})
    sections = narrative.get("sections", [])
    if not any(
        isinstance(section, dict)
        and section.get("kind") == "context"
        and isinstance(section.get("text"), str)
        and section["text"].strip()
        for section in sections
    ):
        raise ValueError("Match Preview requires factual match context.")
    return None


def build_scene_plan(content):
    from content_engine.rendering.scenes import build_match_preview_timeline

    return build_match_preview_timeline(content)


def build_narration_plan(content_item, content, timeline, *, presentation_timezone):
    from content_engine.audio.narration import build_match_preview_narration_plan

    return build_match_preview_narration_plan(
        content_item,
        content,
        timeline,
        presentation_timezone=presentation_timezone,
    )


DEFINITION = ContentFormatDefinition(
    content_type="match_preview",
    display_name="Match Preview",
    lifecycle="pre_match",
    payload_validator=validate_payload,
    scene_plan_builder=build_scene_plan,
    narration_plan_builder=build_narration_plan,
)
