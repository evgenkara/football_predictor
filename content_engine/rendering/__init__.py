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
from content_engine.rendering.renderer import (
    RENDERER_NAME,
    RENDERER_VERSION,
    RenderError,
    render_vertical_video,
)
from content_engine.rendering.scenes import build_timeline
from content_engine.rendering.presentation import RenderPresentationContext, format_kickoff
from content_engine.rendering.validation import RenderInputError, validate_content_item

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
