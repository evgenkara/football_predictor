"""Pure FC-005 motion tokens, easing, and absolute frame-time choreography."""

from dataclasses import dataclass
from enum import Enum
from fractions import Fraction
import math

from content_engine.rendering.design import FPS
from content_engine.rendering.models import Scene, SceneType, Timeline


# Semantic duration tokens. Choreography below refers only to these named values.
FAST_MS = 167
NORMAL_MS = 400
SLOW_MS = 800
TEXT_REVEAL_MS = NORMAL_MS
BAR_REVEAL_MS = SLOW_MS
SCENE_TRANSITION_MS = 300
STAGGER_MS = 133


class Transition(str, Enum):
    FADE = "fade"
    SLIDE_UP_FADE = "slide_up_fade"
    SOFT_LATERAL = "soft_lateral"
    EMPHASIS_RISE = "emphasis_rise"


@dataclass(frozen=True, slots=True)
class FrameTime:
    frame_index: int
    timestamp_ms: Fraction
    scene_index: int
    scene: Scene
    scene_local_ms: Fraction


@dataclass(frozen=True, slots=True)
class SceneMotionState:
    transition: Transition
    opacity: float
    translate_x: float
    translate_y: float
    scale: float
    primary_progress: float
    secondary_progress: float
    body_progress: float
    accent_progress: float
    probability_progress: float
    displayed_percentage: int


def _validated_progress(progress):
    if isinstance(progress, bool) or not isinstance(progress, (int, float)):
        raise ValueError("Easing progress must be numeric.")
    value = float(progress)
    if not math.isfinite(value) or value < 0.0 or value > 1.0:
        raise ValueError("Easing progress must be finite and in 0..1.")
    return value


def linear(progress):
    return _validated_progress(progress)


def ease_out_cubic(progress):
    value = _validated_progress(progress)
    return 1.0 - (1.0 - value) ** 3


def ease_in_out_cubic(progress):
    value = _validated_progress(progress)
    if value < 0.5:
        return 4.0 * value**3
    return 1.0 - ((-2.0 * value + 2.0) ** 3) / 2.0


def ease_in_cubic(progress):
    value = _validated_progress(progress)
    return value**3


EASE_STANDARD = ease_out_cubic
EASE_EMPHASIS = ease_in_out_cubic
EASE_EXIT = ease_in_cubic


def _window(local_ms, delay_ms, duration_ms, easing=EASE_STANDARD):
    if local_ms <= delay_ms:
        return 0.0
    if local_ms >= delay_ms + duration_ms:
        return 1.0
    return easing(float((local_ms - delay_ms) / duration_ms))


def transition_for_scene(scene_type):
    policy = {
        SceneType.BRAND_INTRO: Transition.SLIDE_UP_FADE,
        SceneType.MATCH_TITLE: Transition.SOFT_LATERAL,
        SceneType.PRIMARY_SIGNAL: Transition.EMPHASIS_RISE,
        SceneType.SUPPORTING_SIGNAL: Transition.SOFT_LATERAL,
        SceneType.MATCH_CONTEXT: Transition.SLIDE_UP_FADE,
        SceneType.CTA: Transition.FADE,
    }
    try:
        return policy[scene_type]
    except KeyError as exc:
        raise ValueError(f"Unsupported scene type {scene_type!r}.") from exc


def total_frame_count(timeline, *, fps=FPS):
    if not isinstance(timeline, Timeline):
        raise TypeError("Timeline is required.")
    if not isinstance(fps, int) or isinstance(fps, bool) or fps <= 0:
        raise ValueError("FPS must be a positive integer.")
    frame_units = timeline.duration_ms * fps
    if frame_units % 1000:
        raise ValueError("Timeline duration must align exactly to the frame rate.")
    return frame_units // 1000


def frame_timestamp_ms(frame_index, *, fps=FPS):
    if not isinstance(frame_index, int) or isinstance(frame_index, bool) or frame_index < 0:
        raise ValueError("frame_index must be a non-negative integer.")
    if not isinstance(fps, int) or isinstance(fps, bool) or fps <= 0:
        raise ValueError("FPS must be a positive integer.")
    return Fraction(frame_index * 1000, fps)


def frame_time(timeline, frame_index, *, fps=FPS):
    count = total_frame_count(timeline, fps=fps)
    if frame_index >= count:
        raise ValueError("frame_index is outside the timeline.")
    timestamp = frame_timestamp_ms(frame_index, fps=fps)
    for scene_index, scene in enumerate(timeline.scenes):
        # Scene ownership is half-open: [start_ms, end_ms).
        if scene.start_ms <= timestamp < scene.end_ms:
            return FrameTime(
                frame_index=frame_index,
                timestamp_ms=timestamp,
                scene_index=scene_index,
                scene=scene,
                scene_local_ms=timestamp - scene.start_ms,
            )
    raise ValueError("Timeline contains a missing frame interval.")


def motion_state(scene, scene_local_ms):
    if not isinstance(scene, Scene):
        raise TypeError("Scene is required.")
    if isinstance(scene_local_ms, bool) or not isinstance(scene_local_ms, (int, float, Fraction)):
        raise ValueError("scene_local_ms must be numeric.")
    local = float(scene_local_ms)
    if not math.isfinite(local) or local < 0 or local > scene.duration_ms:
        raise ValueError("scene_local_ms must be within the scene duration.")

    transition = transition_for_scene(scene.scene_type)
    entrance = _window(local, 0, TEXT_REVEAL_MS)
    if scene.scene_type == SceneType.BRAND_INTRO:
        primary = _window(local, 0, 300)
        secondary = _window(local, 100, NORMAL_MS)
        body = _window(local, 50, 300)
        accent = _window(local, 0, NORMAL_MS)
    else:
        primary = _window(local, FAST_MS, TEXT_REVEAL_MS)
        secondary = _window(local, FAST_MS + STAGGER_MS, TEXT_REVEAL_MS)
        body = _window(local, FAST_MS + 2 * STAGGER_MS, TEXT_REVEAL_MS)
        accent = _window(local, FAST_MS + 2 * STAGGER_MS, BAR_REVEAL_MS)

    exit_progress = 0.0
    if scene.scene_type != SceneType.CTA:
        exit_start = scene.duration_ms - SCENE_TRANSITION_MS
        exit_progress = _window(local, exit_start, SCENE_TRANSITION_MS, EASE_EXIT)
    opacity = entrance * (1.0 - exit_progress)

    if transition == Transition.SOFT_LATERAL:
        translate_x = (1.0 - entrance) * 42.0 - exit_progress * 24.0
        translate_y = 0.0
    else:
        translate_x = 0.0
        distance = 62.0 if transition == Transition.EMPHASIS_RISE else 42.0
        translate_y = (1.0 - entrance) * distance - exit_progress * 20.0
    scale = 0.97 + 0.03 * entrance

    probability_progress = 0.0
    displayed_percentage = 0
    if scene.probability is not None:
        probability_progress = scene.probability * accent
        final_percentage = _probability_percentage(scene.probability)
        displayed_percentage = min(final_percentage, round(final_percentage * accent))

    state = SceneMotionState(
        transition=transition,
        opacity=opacity,
        translate_x=translate_x,
        translate_y=translate_y,
        scale=scale,
        primary_progress=primary,
        secondary_progress=secondary,
        body_progress=body,
        accent_progress=accent,
        probability_progress=probability_progress,
        displayed_percentage=displayed_percentage,
    )
    values = (
        state.opacity,
        state.translate_x,
        state.translate_y,
        state.scale,
        state.primary_progress,
        state.secondary_progress,
        state.body_progress,
        state.accent_progress,
        state.probability_progress,
    )
    if not all(math.isfinite(value) for value in values):
        raise ValueError("Motion state must contain only finite values.")
    return state


def _probability_percentage(probability):
    # Kept local to make motion pure and avoid a frames -> motion import cycle.
    from decimal import Decimal, ROUND_HALF_UP

    return int(
        (Decimal(str(probability)) * Decimal("100")).quantize(
            Decimal("1"), rounding=ROUND_HALF_UP
        )
    )
