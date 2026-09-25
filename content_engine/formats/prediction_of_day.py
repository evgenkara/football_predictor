"""Prediction-of-the-Day format definition (FC-005C regression control)."""

from content_engine.formats.base import ContentFormatDefinition


def validate_payload(payload, *, match, signals, content_item=None):
    if not signals:
        raise ValueError("Prediction of the Day requires prediction signals.")
    return None


def build_scene_plan(content):
    from content_engine.rendering.scenes import build_prediction_of_day_timeline

    return build_prediction_of_day_timeline(content)


def build_narration_plan(content_item, content, timeline, *, presentation_timezone):
    from content_engine.audio.narration import build_prediction_narration_plan

    return build_prediction_narration_plan(
        content_item,
        content,
        timeline,
        presentation_timezone=presentation_timezone,
    )


DEFINITION = ContentFormatDefinition(
    content_type="prediction_of_day",
    display_name="Prediction of the Day",
    lifecycle="pre_match",
    payload_validator=validate_payload,
    scene_plan_builder=build_scene_plan,
    narration_plan_builder=build_narration_plan,
)
