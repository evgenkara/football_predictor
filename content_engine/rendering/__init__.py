"""Deterministic, content-only Magicscore vertical video rendering."""

from content_engine.rendering.models import (
    RenderContent,
    RenderAssetBundle,
    RenderCrestAsset,
    RenderMatch,
    RenderSignal,
    Scene,
    SceneType,
    Timeline,
)
from content_engine.rendering.motion import (
    FrameTime,
    SceneEffectsState,
    SceneMotionState,
    ball_position,
    final_state_start_ms,
    frame_time,
    motion_state,
    readable_hold_ms,
    tactical_dot_positions,
    total_frame_count,
)
# The old ORM-bound render service stays lazy: this package's pure motion
# engine can then be reused by the current Django product without registering
# the legacy content_engine database app.
from content_engine.rendering.scenes import build_timeline
from content_engine.rendering.presentation import RenderPresentationContext, format_kickoff
# Validation also imports the legacy ContentItem ORM and is lazy for the same reason.

__all__ = [
    "RENDERER_NAME",
    "RENDERER_VERSION",
    "RenderContent",
    "RenderAssetBundle",
    "RenderCrestAsset",
    "RenderError",
    "RenderInputError",
    "RenderMatch",
    "RenderSignal",
    "FrameTime",
    "Scene",
    "SceneType",
    "SceneMotionState",
    "SceneEffectsState",
    "Timeline",
    "build_timeline",
    "RenderPresentationContext",
    "format_kickoff",
    "ball_position",
    "final_state_start_ms",
    "frame_time",
    "motion_state",
    "readable_hold_ms",
    "render_vertical_video",
    "validate_content_item",
    "total_frame_count",
    "tactical_dot_positions",
]

_LAZY_RENDERER = {"RENDERER_NAME", "RENDERER_VERSION", "RenderError", "render_vertical_video"}
_LAZY_VALIDATION = {"RenderInputError", "validate_content_item"}


def __getattr__(name):
    if name in _LAZY_RENDERER:
        from content_engine.rendering import renderer
        return getattr(renderer, name)
    if name in _LAZY_VALIDATION:
        from content_engine.rendering import validation
        return getattr(validation, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
