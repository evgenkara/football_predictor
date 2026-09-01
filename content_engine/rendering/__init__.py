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
    SceneMotionState,
    frame_time,
    motion_state,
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
    "Timeline",
    "build_timeline",
    "RenderPresentationContext",
    "format_kickoff",
    "frame_time",
    "motion_state",
    "render_vertical_video",
    "validate_content_item",
    "total_frame_count",
]
