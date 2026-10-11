"""Pure FC-005C motion tokens, effects, and absolute frame-time choreography."""

from dataclasses import dataclass
from enum import Enum
from fractions import Fraction
import math

from content_engine.rendering.design import (
    CAMERA_ZOOM_MAX,
    CREST_BREATHE_SCALE,
    FPS,
    LIGHT_SWEEP_MS,
    PARALLAX_BACKGROUND_PX,
    PARALLAX_CREST_PX,
    PARALLAX_GRID_PX,
    PARALLAX_SURFACE_PX,
    PARALLAX_TEXT_PX,
)
from content_engine.rendering.models import Scene, SceneType, Timeline
from content_engine.presentation import MotionProfile, get_presentation_profile


# Semantic duration tokens. Choreography below refers only to named values.
FAST_MS = 167
NORMAL_MS = 400
SLOW_MS = 800
TEXT_REVEAL_MS = NORMAL_MS
BAR_REVEAL_MS = 1200
SCENE_TRANSITION_MS = 500
STAGGER_MS = 133


class Transition(str, Enum):
    """The three restrained transition styles used by FC-005C."""

    PITCH_LINE_WIPE = "pitch_line_wipe"
    SURFACE_SLIDE = "surface_slide"
    ACCENT_SWEEP = "accent_sweep"


@dataclass(frozen=True, slots=True)
class FrameTime:
    frame_index: int
    timestamp_ms: Fraction
    scene_index: int
    scene: Scene
    scene_local_ms: Fraction


@dataclass(frozen=True, slots=True)
class TacticalDot:
    x: float
    y: float
    pulse: float


@dataclass(frozen=True, slots=True)
class SceneEffectsState:
    """Deterministic decorative state derived only from scene and local time."""

    background_offset: tuple[float, float]
    grid_offset: tuple[float, float]
    surface_offset: tuple[float, float]
    text_offset: tuple[float, float]
    camera_scale: float
    light_sweep_progress: float
    crest_scale: float
    crest_offset: tuple[float, float]
    ball_position: tuple[float, float]
    ball_progress: float
    ball_opacity: float
    accent_progress: float
    transition_in_progress: float
    transition_out_progress: float
    tactical_dots: tuple[TacticalDot, ...]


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
    effects: SceneEffectsState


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



# ============================================================
# MAGICSCORE MOTION STAGE 1
# ============================================================

def ease_out_quint(progress):
    """Fast initial movement with a very soft final landing."""
    value = _validated_progress(progress)
    return 1.0 - (1.0 - value) ** 5


def kinetic_slide_progress(progress):
    """
    Stronger motion curve for UI panels/text.

    This is intentionally not a linear fade:
    the element covers most of its travel early and then
    settles gently into its final position.
    """
    return ease_out_quint(progress)


def team_lock_scale(progress):
    """
    Premium team-mark lock-in.

    Starts smaller, briefly passes through a tiny optical
    overshoot and settles at exactly 1.0.

    No bounce loop. No cartoon spring.
    """
    value = _validated_progress(progress)

    base = 0.90 + 0.10 * ease_out_quint(value)

    # Small controlled optical overshoot.
    # sin(pi*x) is zero at both endpoints.
    overshoot = 0.022 * math.sin(math.pi * value)

    return base + overshoot


def team_lock_offset(progress, travel_px):
    """
    Horizontal travel for opposing team marks.

    Negative travel_px = enters from left.
    Positive travel_px = enters from right.
    """
    value = kinetic_slide_progress(progress)

    if isinstance(travel_px, bool) or not isinstance(
        travel_px,
        (int, float),
    ):
        raise ValueError(
            "travel_px must be numeric."
        )

    return float(travel_px) * (1.0 - value)


def chase_head_position(progress):
    """
    Moving highlight head for analytical bars.
    """
    return ease_out_quint(progress)


# ============================================================
# END MAGICSCORE MOTION STAGE 1
# ============================================================


EASE_STANDARD = ease_out_cubic
EASE_EMPHASIS = ease_in_out_cubic
EASE_EXIT = ease_in_cubic


def _window(local_ms, delay_ms, duration_ms, easing=EASE_STANDARD):
    if local_ms <= delay_ms:
        return 0.0
    if local_ms >= delay_ms + duration_ms:
        return 1.0
    return easing(float((local_ms - delay_ms) / duration_ms))


def transition_for_scene(scene_type, motion_profile=None):
    profile = motion_profile or get_presentation_profile("prediction_of_day").motion
    if not isinstance(profile, MotionProfile):
        raise TypeError("motion_profile must be a MotionProfile.")
    policy = {
        SceneType.BRAND_INTRO: Transition.PITCH_LINE_WIPE,
        SceneType.MATCH_TITLE: Transition.SURFACE_SLIDE,
        SceneType.PRIMARY_SIGNAL: Transition.ACCENT_SWEEP,
        SceneType.SUPPORTING_SIGNAL: Transition.SURFACE_SLIDE,
        SceneType.MATCH_CONTEXT: Transition.PITCH_LINE_WIPE,
        SceneType.STAT_COMPARISON: Transition.SURFACE_SLIDE,
        SceneType.FINAL_SCORE: Transition.PITCH_LINE_WIPE,
        SceneType.REVIEW_SIGNAL: Transition.ACCENT_SWEEP,
        SceneType.WEEKEND_INTRO: Transition.ACCENT_SWEEP,
        SceneType.WEEKEND_FIXTURE: Transition.SURFACE_SLIDE,
        SceneType.ROUND_TITLE: Transition.PITCH_LINE_WIPE,
        SceneType.ROUND_NUMBERS: Transition.ACCENT_SWEEP,
        SceneType.ROUND_RESULTS: Transition.SURFACE_SLIDE,
        SceneType.ROUND_HIGHLIGHT: Transition.ACCENT_SWEEP,
        SceneType.ROUND_SUMMARY: Transition.PITCH_LINE_WIPE,
        SceneType.CTA: Transition.ACCENT_SWEEP,
    }
    format_overrides = {
        "pitch_reveal": {
            SceneType.BRAND_INTRO: Transition.PITCH_LINE_WIPE,
            SceneType.MATCH_TITLE: Transition.PITCH_LINE_WIPE,
            SceneType.MATCH_CONTEXT: Transition.SURFACE_SLIDE,
            SceneType.PRIMARY_SIGNAL: Transition.ACCENT_SWEEP,
        },
        "panel_slide": {
            SceneType.BRAND_INTRO: Transition.SURFACE_SLIDE,
            SceneType.MATCH_TITLE: Transition.SURFACE_SLIDE,
            SceneType.STAT_COMPARISON: Transition.SURFACE_SLIDE,
            SceneType.CTA: Transition.SURFACE_SLIDE,
        },
        "result_wipe": {
            SceneType.BRAND_INTRO: Transition.ACCENT_SWEEP,
            SceneType.FINAL_SCORE: Transition.PITCH_LINE_WIPE,
            SceneType.REVIEW_SIGNAL: Transition.ACCENT_SWEEP,
            SceneType.CTA: Transition.PITCH_LINE_WIPE,
        },
        "fixture_stack": {
            SceneType.BRAND_INTRO: Transition.ACCENT_SWEEP,
            SceneType.WEEKEND_INTRO: Transition.PITCH_LINE_WIPE,
            SceneType.WEEKEND_FIXTURE: Transition.SURFACE_SLIDE,
            SceneType.CTA: Transition.ACCENT_SWEEP,
        },
        "scoreboard_roll": {
            SceneType.BRAND_INTRO: Transition.ACCENT_SWEEP,
            SceneType.ROUND_TITLE: Transition.PITCH_LINE_WIPE,
            SceneType.ROUND_NUMBERS: Transition.ACCENT_SWEEP,
            SceneType.ROUND_RESULTS: Transition.SURFACE_SLIDE,
            SceneType.ROUND_HIGHLIGHT: Transition.ACCENT_SWEEP,
            SceneType.ROUND_SUMMARY: Transition.PITCH_LINE_WIPE,
            SceneType.CTA: Transition.ACCENT_SWEEP,
        },
    }
    try:
        return format_overrides.get(profile.transition_style, {}).get(scene_type, policy[scene_type])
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
        if scene.start_ms <= timestamp < scene.end_ms:
            return FrameTime(
                frame_index=frame_index,
                timestamp_ms=timestamp,
                scene_index=scene_index,
                scene=scene,
                scene_local_ms=timestamp - scene.start_ms,
            )
    raise ValueError("Timeline contains a missing frame interval.")


def ball_position(progress, start, control, end):
    """Return one exact deterministic quadratic Bezier position."""

    value = _validated_progress(progress)
    points = (start, control, end)
    if any(
        not isinstance(point, tuple)
        or len(point) != 2
        or any(
            isinstance(coordinate, bool)
            or not isinstance(coordinate, (int, float))
            or not math.isfinite(float(coordinate))
            for coordinate in point
        )
        for point in points
    ):
        raise ValueError("Ball trajectory points must contain finite numeric pairs.")
    if value == 0.0:
        return float(start[0]), float(start[1])
    if value == 1.0:
        return float(end[0]), float(end[1])
    inverse = 1.0 - value
    return (
        inverse * inverse * start[0] + 2 * inverse * value * control[0] + value * value * end[0],
        inverse * inverse * start[1] + 2 * inverse * value * control[1] + value * value * end[1],
    )


_TACTICAL_PATHS = (
    ((0.16, 0.23), (0.31, 0.38), (0.44, 0.31)),
    ((0.73, 0.20), (0.59, 0.43), (0.69, 0.55)),
    ((0.22, 0.67), (0.45, 0.59), (0.55, 0.78)),
    ((0.80, 0.72), (0.63, 0.66), (0.46, 0.84)),
)


def _validated_local_time(scene, scene_local_ms):
    if isinstance(scene_local_ms, bool) or not isinstance(scene_local_ms, (int, float, Fraction)):
        raise ValueError("scene_local_ms must be numeric.")
    local = float(scene_local_ms)
    if not math.isfinite(local) or local < 0 or local > scene.duration_ms:
        raise ValueError("scene_local_ms must be within the scene duration.")
    return local


def tactical_dot_positions(scene, scene_local_ms):
    """Decorative normalized tactical paths; they do not represent players."""

    if not isinstance(scene, Scene):
        raise TypeError("Scene is required.")
    local = _validated_local_time(scene, scene_local_ms)
    absolute_ms = scene.start_ms + local
    dots = []
    for index, (start, control, end) in enumerate(_TACTICAL_PATHS):
        path_progress = (absolute_ms / (7200.0 + index * 600.0) + index * 0.19) % 1.0
        normalized = ball_position(path_progress, start, control, end)
        pulse = 0.72 + 0.28 * math.sin(absolute_ms / 560.0 + index * 1.3)
        dots.append(TacticalDot(normalized[0], normalized[1], pulse))
    return tuple(dots)


def _content_progress(scene_type, local):
    """Scene-role choreography with an explicit final readable state."""

    if scene_type == SceneType.BRAND_INTRO:
        return (
            _window(local, 0, 450),
            _window(local, 150, 500),
            _window(local, 300, 600),
            _window(local, 200, 700),
        )
    if scene_type == SceneType.MATCH_TITLE:
        return (
            _window(local, 200, 800),
            _window(local, 500, 800),
            _window(local, 700, 800),
            _window(local, 1000, 800),
        )
    if scene_type == SceneType.PRIMARY_SIGNAL:
        return (
            _window(local, 200, 700),
            _window(local, 500, 800),
            _window(local, 800, 700),
            _window(local, 900, BAR_REVEAL_MS, EASE_EMPHASIS),
        )
    if scene_type in (
        SceneType.SUPPORTING_SIGNAL,
        SceneType.STAT_COMPARISON,
        SceneType.REVIEW_SIGNAL,
    ):
        return (
            _window(local, 150, 600),
            _window(local, 400, 700),
            _window(local, 650, 600),
            _window(local, 700, 1100, EASE_EMPHASIS),
        )
    if scene_type == SceneType.CTA:
        return (
            _window(local, 100, 500),
            _window(local, 300, 700),
            _window(local, 400, 600),
            _window(local, 600, 900),
        )
    return (
        _window(local, 150, 600),
        _window(local, 400, 700),
        _window(local, 650, 600),
        _window(local, 700, 800),
    )


_FINAL_STATE_START_MS = {
    SceneType.BRAND_INTRO: 900,
    SceneType.MATCH_TITLE: 1800,
    SceneType.PRIMARY_SIGNAL: 2100,
    SceneType.SUPPORTING_SIGNAL: 1800,
    SceneType.MATCH_CONTEXT: 1500,
    SceneType.STAT_COMPARISON: 1800,
    SceneType.FINAL_SCORE: 1800,
    SceneType.REVIEW_SIGNAL: 1800,
    SceneType.WEEKEND_INTRO: 1500,
    SceneType.WEEKEND_FIXTURE: 1800,
    SceneType.ROUND_TITLE: 1800,
    SceneType.ROUND_NUMBERS: 1800,
    SceneType.ROUND_RESULTS: 1800,
    SceneType.ROUND_HIGHLIGHT: 1800,
    SceneType.ROUND_SUMMARY: 1800,
    SceneType.CTA: 1500,
}


def final_state_start_ms(scene):
    if not isinstance(scene, Scene):
        raise TypeError("Scene is required.")
    return _FINAL_STATE_START_MS[scene.scene_type]


def readable_hold_ms(scene):
    """Milliseconds with all content final before an optional exit begins."""

    tail = 0 if scene.scene_type == SceneType.CTA else SCENE_TRANSITION_MS
    return max(0, scene.duration_ms - tail - final_state_start_ms(scene))


def _light_sweep_progress(scene_type, local, profile):
    starts = {
        SceneType.BRAND_INTRO: 450,
        SceneType.MATCH_TITLE: 2100,
        SceneType.PRIMARY_SIGNAL: 2450,
        SceneType.FINAL_SCORE: 2100,
        SceneType.REVIEW_SIGNAL: 2100,
        SceneType.ROUND_TITLE: 1900,
        SceneType.ROUND_NUMBERS: 2100,
        SceneType.ROUND_HIGHLIGHT: 2100,
        SceneType.ROUND_SUMMARY: 2100,
        SceneType.CTA: 1350,
    }
    start = starts.get(scene_type)
    duration = max(200, round(LIGHT_SWEEP_MS / max(0.2, profile.sweep_speed_scale)))
    return 0.0 if start is None else _window(local, start, duration, linear)


def _ball_effect(scene_type, local):
    policies = {
        SceneType.BRAND_INTRO: (100, 1000, (150.0, 1515.0), (505.0, 1370.0), (880.0, 1510.0)),
        SceneType.PRIMARY_SIGNAL: (250, 1450, (168.0, 1505.0), (510.0, 1320.0), (866.0, 1390.0)),
        SceneType.SUPPORTING_SIGNAL: (450, 1050, (260.0, 1518.0), (520.0, 1430.0), (808.0, 1510.0)),
        SceneType.REVIEW_SIGNAL: (450, 1050, (260.0, 1518.0), (520.0, 1430.0), (808.0, 1510.0)),
    }
    policy = policies.get(scene_type)
    if policy is None:
        return (540.0, 1510.0), 0.0, 0.0
    delay, duration, start, control, end = policy
    progress = _window(local, delay, duration, ease_in_out_cubic)
    fade_in = _window(local, delay, 180)
    fade_out = _window(local, delay + duration, 260, EASE_EXIT)
    opacity = fade_in * (1.0 - fade_out)
    return ball_position(progress, start, control, end), progress, opacity


def _effects_state(scene, local, entrance, exit_progress, profile):
    absolute_ms = scene.start_ms + local
    phase = absolute_ms * 2.0 * math.pi / 12000.0
    background_offset = (
        PARALLAX_BACKGROUND_PX * profile.drift_scale * math.sin(phase),
        PARALLAX_BACKGROUND_PX * profile.drift_scale * 0.52 * math.cos(phase * 0.83),
    )
    grid_offset = (
        PARALLAX_GRID_PX * profile.drift_scale * math.sin(phase * 1.11 + 0.6),
        PARALLAX_GRID_PX * profile.drift_scale * 0.64 * math.cos(phase * 0.91 + 0.2),
    )
    surface_offset = (
        PARALLAX_SURFACE_PX * profile.drift_scale * math.sin(phase * 0.67),
        PARALLAX_SURFACE_PX * profile.drift_scale * 0.58 * math.cos(phase * 0.72),
    )
    text_offset = (
        PARALLAX_TEXT_PX * profile.drift_scale * math.sin(phase * 0.53),
        PARALLAX_TEXT_PX * profile.drift_scale * 0.45 * math.cos(phase * 0.57),
    )
    camera_scale = 1.0 + (profile.camera_zoom_max - 1.0) * (
        0.5 - 0.5 * math.cos(absolute_ms * 2.0 * math.pi / 16000.0)
    )
    crest_wave = 0.5 + 0.5 * math.sin(absolute_ms * 2.0 * math.pi / 3400.0)
    crest_scale = 1.0 + (CREST_BREATHE_SCALE - 1.0) * crest_wave
    crest_offset = (
        PARALLAX_CREST_PX * math.sin(phase * 1.21 + 0.4),
        PARALLAX_CREST_PX * 0.72 * math.cos(phase * 1.08),
    )
    ball, ball_progress, ball_opacity = _ball_effect(scene.scene_type, local)
    border_delay = 1050 if scene.scene_type == SceneType.PRIMARY_SIGNAL else 800
    accent_progress = _window(local, border_delay, 1000, ease_in_out_cubic)
    effects = SceneEffectsState(
        background_offset=background_offset,
        grid_offset=grid_offset,
        surface_offset=surface_offset,
        text_offset=text_offset,
        camera_scale=camera_scale,
        light_sweep_progress=_light_sweep_progress(scene.scene_type, local, profile),
        crest_scale=crest_scale,
        crest_offset=crest_offset,
        ball_position=ball,
        ball_progress=ball_progress,
        ball_opacity=ball_opacity,
        accent_progress=accent_progress,
        transition_in_progress=entrance,
        transition_out_progress=exit_progress,
        tactical_dots=tactical_dot_positions(scene, local)[:max(0, min(4, round(4 * profile.particle_density)))],
    )
    numeric = (
        *effects.background_offset,
        *effects.grid_offset,
        *effects.surface_offset,
        *effects.text_offset,
        effects.camera_scale,
        effects.light_sweep_progress,
        effects.crest_scale,
        *effects.crest_offset,
        *effects.ball_position,
        effects.ball_progress,
        effects.ball_opacity,
        effects.accent_progress,
        effects.transition_in_progress,
        effects.transition_out_progress,
        *(coordinate for dot in effects.tactical_dots for coordinate in (dot.x, dot.y, dot.pulse)),
    )
    if not all(math.isfinite(value) for value in numeric):
        raise ValueError("Effect state must contain only finite values.")
    return effects


def motion_state(scene, scene_local_ms, *, motion_profile=None):
    if not isinstance(scene, Scene):
        raise TypeError("Scene is required.")
    local = _validated_local_time(scene, scene_local_ms)

    profile = motion_profile or get_presentation_profile("prediction_of_day").motion
    if not isinstance(profile, MotionProfile):
        raise TypeError("motion_profile must be a MotionProfile.")
    transition = transition_for_scene(scene.scene_type, profile)
    entrance = _window(local, 0, TEXT_REVEAL_MS)
    primary, secondary, body, accent = _content_progress(scene.scene_type, local)

    exit_progress = 0.0
    if scene.scene_type != SceneType.CTA:
        exit_start = scene.duration_ms - SCENE_TRANSITION_MS
        exit_progress = _window(local, exit_start, SCENE_TRANSITION_MS, EASE_EXIT)
    opacity = entrance * (1.0 - exit_progress)

    if transition == Transition.SURFACE_SLIDE:
        translate_x = profile.panel_direction * ((1.0 - entrance) * 42.0 - exit_progress * 24.0)
        translate_y = 0.0
    else:
        translate_x = 0.0
        distance = 54.0 if transition == Transition.ACCENT_SWEEP else 42.0
        translate_y = (1.0 - entrance) * distance - exit_progress * 20.0
    scale = 0.97 + 0.03 * entrance

    probability_progress = 0.0
    displayed_percentage = 0
    if scene.probability is not None:
        probability_progress = min(scene.probability, scene.probability * accent)
        final_percentage = _probability_percentage(scene.probability)
        displayed_percentage = min(
            final_percentage,
            math.floor(final_percentage * accent + 0.5),
        )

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
        effects=_effects_state(scene, local, entrance, exit_progress, profile),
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
    from decimal import Decimal, ROUND_HALF_UP

    return int(
        (Decimal(str(probability)) * Decimal("100")).quantize(
            Decimal("1"), rounding=ROUND_HALF_UP
        )
    )
