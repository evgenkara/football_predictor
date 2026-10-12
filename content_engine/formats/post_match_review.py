"""Honest single-match prediction review format definition."""

import math

from content_engine.formats.base import ContentFormatDefinition
from content_engine.formats.settlement import settle_selection
from content_engine.rendering.models import (
    RenderFinalScore,
    RenderPostMatchReview,
    RenderReviewSignal,
)


SUPPORTED_MARKETS = {"match_result", "total_goals", "both_teams_to_score"}


def _score(value, name):
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a non-negative integer.")
    return value


def _probability(value):
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or not 0 <= value <= 1
    ):
        raise ValueError("Review probability must be a finite value in 0..1.")
    return float(value)


def validate_payload(payload, *, match, signals, content_item=None):
    namespace = payload.get("post_match_review")
    if not isinstance(namespace, dict):
        raise ValueError("Post-match Review requires post_match_review data.")
    final = namespace.get("final_score")
    if not isinstance(final, dict):
        raise ValueError("Post-match Review requires a final score.")
    final_score = RenderFinalScore(
        _score(final.get("home"), "final_score.home"),
        _score(final.get("away"), "final_score.away"),
    )
    raw_signals = namespace.get("reviewed_signals")
    if not isinstance(raw_signals, list) or not 1 <= len(raw_signals) <= 3:
        raise ValueError("Post-match Review requires 1..3 reviewed signals.")
    reviewed = []
    prediction = payload.get("prediction")
    if not isinstance(prediction, dict) or not isinstance(prediction.get("snapshot_id"), int):
        raise ValueError("Post-match Review requires exact prediction snapshot provenance.")
    prediction_signals = prediction.get("signals")
    if not isinstance(prediction_signals, list) or len(prediction_signals) < len(raw_signals):
        raise ValueError("Post-match Review requires its pre-match signal payload.")
    for index, raw in enumerate(raw_signals):
        if not isinstance(raw, dict) or raw.get("market") not in SUPPORTED_MARKETS:
            raise ValueError("Post-match Review market is unsupported.")
        label = raw.get("label")
        if not isinstance(label, str) or not label.strip():
            raise ValueError("Post-match Review selection label is required.")
        status = raw.get("outcome_status")
        if status not in {"correct", "incorrect"}:
            raise ValueError("Review outcome must be correct or incorrect.")
        expected_correct = settle_selection(
            market=raw["market"],
            selection=raw.get("selection"),
            line=raw.get("line"),
            home_score=final_score.home_score,
            away_score=final_score.away_score,
        )
        if status != ("correct" if expected_correct else "incorrect"):
            raise ValueError("Review outcome does not match deterministic settlement.")
        source_signal = prediction_signals[index]
        if (
            not isinstance(source_signal, dict)
            or source_signal.get("market") != raw["market"]
            or source_signal.get("label") != label
            or source_signal.get("probability") != raw.get("probability")
        ):
            raise ValueError("Reviewed signals must match their pre-match signal ordering.")
        reviewed.append(
            RenderReviewSignal(
                raw["market"], label.strip(), _probability(raw.get("probability")), status
            )
        )
    if (
        content_item is None
        or content_item.primary_match_id is None
        or content_item.prediction_snapshot_id is None
        or payload.get("match", {}).get("id") != content_item.primary_match_id
        or prediction["snapshot_id"] != content_item.prediction_snapshot_id
    ):
        raise ValueError("Post-match Review payload provenance must match its pinned rows.")
    return RenderPostMatchReview(final_score, tuple(reviewed))


def build_scene_plan(content):
    from content_engine.rendering.scenes import build_post_match_review_timeline

    return build_post_match_review_timeline(content)


def build_narration_plan(content_item, content, timeline, *, presentation_timezone):
    from content_engine.audio.narration import build_post_match_review_narration_plan

    return build_post_match_review_narration_plan(
        content_item,
        content,
        timeline,
        presentation_timezone=presentation_timezone,
    )


DEFINITION = ContentFormatDefinition(
    content_type="post_match_recap",
    display_name="Post-match Review",
    lifecycle="post_match",
    payload_validator=validate_payload,
    scene_plan_builder=build_scene_plan,
    narration_plan_builder=build_narration_plan,
)
