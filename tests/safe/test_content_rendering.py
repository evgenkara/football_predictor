import ast
from datetime import datetime, timezone
import hashlib
import math
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

from django.db import connection
from django.test import SimpleTestCase, TestCase
from django.test.utils import CaptureQueriesContext
from PIL import Image, ImageDraw

from content_engine.models import ContentItem, ContentRender, PublicationJob
from content_engine.rendering.design import (
    BOTTOM_SAFE,
    CAMERA_ZOOM_MAX,
    COLORS,
    CREST_BREATHE_SCALE,
    FRAME_HEIGHT,
    FRAME_WIDTH,
    SIDE_SAFE,
    TOP_SAFE,
    TYPOGRAPHY,
)
from content_engine.rendering.ffmpeg import (
    encode_frame_sequence,
    MediaToolError,
    VideoMetadata,
    encode_scenes,
)
from content_engine.rendering.frames import (
    FrameRenderer,
    PITCH_BOUNDS,
    contained_size,
    football_trajectory,
    match_crest_placements,
    probability_bar_width,
    probability_percentage,
    render_scene_frame,
)
from content_engine.rendering.layout import Bounds, SAFE_BOUNDS, fit_text
from content_engine.rendering.models import RenderContent, RenderMatch, RenderSignal, SceneType
from content_engine.rendering.models import RenderAssetBundle, RenderCrestAsset
from content_engine.rendering.motion import (
    BAR_REVEAL_MS,
    EASE_EMPHASIS,
    EASE_EXIT,
    EASE_STANDARD,
    FAST_MS,
    NORMAL_MS,
    SCENE_TRANSITION_MS,
    SLOW_MS,
    TEXT_REVEAL_MS,
    ball_position,
    ease_in_out_cubic,
    ease_out_cubic,
    frame_time,
    frame_timestamp_ms,
    final_state_start_ms,
    linear,
    motion_state,
    readable_hold_ms,
    tactical_dot_positions,
    total_frame_count,
    transition_for_scene,
)
from content_engine.rendering.renderer import (
    RENDERER_NAME,
    RENDERER_VERSION,
    RenderError,
    render_vertical_video,
    sha256_file,
)
from content_engine.rendering.presentation import (
    PresentationError,
    RenderPresentationContext,
    format_kickoff,
)
from content_engine.rendering.scenes import build_timeline
from content_engine.rendering.validation import RenderInputError, validate_content_item


def render_content(*, signals=()):
    return RenderContent(
        content_type="prediction_of_day" if signals else "match_preview",
        title="North City vs South United",
        hook="A synthetic match preview for renderer testing.",
        script_text="A deterministic synthetic script used only by renderer tests.",
        match=RenderMatch(
            home_team="North City",
            away_team="South United",
            tournament="Example League",
            kickoff_at="2026-09-03T18:00:00Z",
        ),
        context="The synthetic match is scheduled in Example League.",
        cta="See the full match analysis in Magicscore.",
        signals=tuple(signals),
    )


def content_payload(*, prediction=True, probability=0.68):
    payload = {
        "version": "content.v1",
        "content_type": "prediction_of_day" if prediction else "match_preview",
        "generator": {"name": "deterministic_template", "version": "fc003.v1"},
        "match": {
            "id": 42,
            "home_team": "North City",
            "away_team": "South United",
            "tournament": "Example League",
            "country_code": "EX",
            "kickoff_at": "2026-09-03T18:00:00Z",
        },
        "narrative": {
            "hook": "A synthetic match preview for renderer testing.",
            "sections": [
                {"kind": "hook", "text": "Synthetic hook.", "facts": []},
                {
                    "kind": "context",
                    "text": "The synthetic match is scheduled in Example League.",
                    "facts": [],
                },
            ],
        },
        "cta": {"text": "See the full match analysis in Magicscore."},
    }
    if prediction:
        payload["prediction"] = {
            "snapshot_id": 7,
            "signals": [
                {
                    "market": "both_teams_to_score",
                    "label": "Both teams to score — Yes",
                    "probability": probability,
                    "separation": 0.36,
                },
                {
                    "market": "match_result",
                    "label": "North City win",
                    "probability": 0.61,
                    "separation": 0.31,
                },
                {
                    "market": "total_goals",
                    "label": "Over 2.5 goals",
                    "probability": 0.57,
                    "separation": 0.14,
                },
            ],
        }
    return payload


class TimelineTests(SimpleTestCase):
    def test_prediction_content_builds_expected_scene_sequence(self):
        signals = (
            RenderSignal("Both teams to score — Yes", 0.68),
            RenderSignal("North City win", 0.61),
            RenderSignal("Over 2.5 goals", 0.57),
        )
        timeline = build_timeline(render_content(signals=signals))
        self.assertEqual(
            [scene.scene_type for scene in timeline.scenes],
            [
                SceneType.BRAND_INTRO,
                SceneType.MATCH_TITLE,
                SceneType.PRIMARY_SIGNAL,
                SceneType.SUPPORTING_SIGNAL,
                SceneType.SUPPORTING_SIGNAL,
                SceneType.CTA,
            ],
        )

    def test_preview_without_prediction_omits_signal_scenes(self):
        types = [scene.scene_type for scene in build_timeline(render_content()).scenes]
        self.assertEqual(
            types,
            [SceneType.BRAND_INTRO, SceneType.MATCH_TITLE, SceneType.MATCH_CONTEXT, SceneType.CTA],
        )

    def test_scene_timings_are_monotonic_and_non_overlapping(self):
        timeline = build_timeline(
            render_content(signals=(RenderSignal("North City win", 0.61),))
        )
        for previous, current in zip(timeline.scenes, timeline.scenes[1:]):
            self.assertLess(previous.start_ms, current.start_ms)
            self.assertEqual(previous.end_ms, current.start_ms)

    def test_total_duration_is_deterministic(self):
        first = build_timeline(render_content())
        second = build_timeline(render_content())
        self.assertEqual(first, second)
        self.assertEqual(first.duration_ms, 15000)

    def test_missing_supporting_signals_are_skipped(self):
        timeline = build_timeline(
            render_content(signals=(RenderSignal("North City win", 0.61),))
        )
        self.assertNotIn(SceneType.SUPPORTING_SIGNAL, [s.scene_type for s in timeline.scenes])
        self.assertEqual(timeline.duration_ms, 12800)

    def test_payload_order_is_preserved(self):
        signals = (RenderSignal("First", 0.51), RenderSignal("Second", 0.91))
        timeline = build_timeline(render_content(signals=signals))
        self.assertEqual(timeline.scenes[2].headline, "First")
        self.assertEqual(timeline.scenes[3].headline, "Second")

    def test_two_supporting_signals_restore_readable_fc005c_profile(self):
        signals = (
            RenderSignal("Primary", 0.68),
            RenderSignal("Support one", 0.61),
            RenderSignal("Support two", 0.57),
        )
        timeline = build_timeline(render_content(signals=signals))
        self.assertEqual(timeline.duration_ms, 20400)
        self.assertGreaterEqual(timeline.duration_ms, 20000)
        self.assertLessEqual(timeline.duration_ms, 22000)
        self.assertNotEqual(timeline.duration_ms, 13000)
        self.assertEqual(
            [scene.duration_ms for scene in timeline.scenes],
            [1500, 3800, 5000, 3800, 3800, 2500],
        )

    def test_primary_only_and_preview_profiles_remain_appropriately_shorter(self):
        primary_only = build_timeline(
            render_content(signals=(RenderSignal("Primary", 0.68),))
        )
        preview = build_timeline(render_content())
        full = build_timeline(
            render_content(
                signals=(
                    RenderSignal("Primary", 0.68),
                    RenderSignal("Support one", 0.61),
                    RenderSignal("Support two", 0.57),
                )
            )
        )
        self.assertEqual(primary_only.duration_ms, 12800)
        self.assertEqual(preview.duration_ms, 15000)
        self.assertLess(preview.duration_ms, full.duration_ms)
        self.assertLess(primary_only.duration_ms, full.duration_ms)


class EasingTests(SimpleTestCase):
    def test_easing_endpoints_are_exact_and_bounded(self):
        for easing in (linear, ease_out_cubic, ease_in_out_cubic):
            with self.subTest(easing=easing.__name__):
                self.assertEqual(easing(0.0), 0.0)
                self.assertEqual(easing(1.0), 1.0)
                values = [easing(index / 100) for index in range(101)]
                self.assertTrue(all(0.0 <= value <= 1.0 for value in values))
                self.assertEqual(values, [easing(index / 100) for index in range(101)])

    def test_invalid_easing_progress_is_rejected(self):
        for value in (-0.01, 1.01, float("nan"), float("inf"), True, "0.5"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                ease_out_cubic(value)

    def test_semantic_motion_tokens_are_defined(self):
        self.assertEqual((FAST_MS, NORMAL_MS, SLOW_MS), (167, 400, 800))
        self.assertIs(EASE_STANDARD, ease_out_cubic)
        self.assertIs(EASE_EMPHASIS, ease_in_out_cubic)
        self.assertTrue(callable(EASE_EXIT))
        self.assertGreater(TEXT_REVEAL_MS, 0)
        self.assertGreater(BAR_REVEAL_MS, 0)
        self.assertGreater(SCENE_TRANSITION_MS, 0)


class FrameTimingTests(SimpleTestCase):
    def setUp(self):
        self.timeline = build_timeline(render_content())

    def test_frame_zero_maps_to_time_zero(self):
        timing = frame_time(self.timeline, 0)
        self.assertEqual(timing.timestamp_ms, 0)
        self.assertEqual(timing.scene_local_ms, 0)

    def test_total_and_last_frame_are_exact(self):
        self.assertEqual(total_frame_count(self.timeline), 450)
        last = frame_time(self.timeline, 449)
        self.assertEqual(last.timestamp_ms, frame_timestamp_ms(449))
        self.assertLess(last.timestamp_ms, self.timeline.duration_ms)

    def test_scene_boundary_uses_half_open_policy(self):
        before = frame_time(self.timeline, 44)
        boundary = frame_time(self.timeline, 45)
        self.assertEqual(before.scene.scene_type, SceneType.BRAND_INTRO)
        self.assertEqual(boundary.timestamp_ms, 1500)
        self.assertEqual(boundary.scene.scene_type, SceneType.MATCH_TITLE)
        self.assertEqual(boundary.scene_local_ms, 0)

    def test_every_frame_has_one_interval_and_count_is_deterministic(self):
        first = [frame_time(self.timeline, index).scene_index for index in range(450)]
        second = [frame_time(self.timeline, index).scene_index for index in range(450)]
        self.assertEqual(first, second)
        self.assertEqual(len(first), 450)
        with self.assertRaises(ValueError):
            frame_time(self.timeline, 450)


class MotionStateTests(SimpleTestCase):
    def setUp(self):
        signals = (
            RenderSignal("Both teams to score — Yes", 0.68),
            RenderSignal("Over 2.5 goals", 0.61),
        )
        self.timeline = build_timeline(render_content(signals=signals))

    def test_brand_starts_hidden_offset_and_reaches_visible_state(self):
        scene = self.timeline.scenes[0]
        start = motion_state(scene, 0)
        settled = motion_state(scene, 900)
        self.assertEqual(start.opacity, 0.0)
        self.assertGreater(start.translate_y, 0)
        self.assertEqual(settled.opacity, 1.0)
        self.assertEqual(settled.translate_y, 0.0)
        self.assertEqual(settled.primary_progress, 1.0)
        self.assertEqual(settled.accent_progress, 1.0)

    def test_probability_bar_and_count_finish_at_exact_payload_value(self):
        scene = self.timeline.scenes[2]
        start = motion_state(scene, 0)
        settled = motion_state(scene, 2200)
        self.assertEqual(start.probability_progress, 0.0)
        self.assertEqual(settled.probability_progress, scene.probability)
        self.assertEqual(settled.displayed_percentage, probability_percentage(scene.probability))
        for index in range(0, 2201, 100):
            state = motion_state(scene, index)
            self.assertLessEqual(state.probability_progress, scene.probability)
            self.assertLessEqual(state.displayed_percentage, probability_percentage(scene.probability))

    def test_cta_finishes_visible_and_transitions_are_deterministic(self):
        scene = self.timeline.scenes[-1]
        state = motion_state(scene, 1500)
        self.assertEqual(state.opacity, 1.0)
        self.assertEqual(state.accent_progress, 1.0)
        self.assertEqual(transition_for_scene(scene.scene_type), state.transition)
        self.assertEqual(state, motion_state(scene, 1500))

    def test_all_motion_values_are_finite(self):
        for scene in self.timeline.scenes:
            for local_ms in (0, scene.duration_ms // 2, scene.duration_ms):
                state = motion_state(scene, local_ms)
                numeric = (
                    state.opacity,
                    state.translate_x,
                    state.translate_y,
                    state.scale,
                    state.primary_progress,
                    state.secondary_progress,
                    state.body_progress,
                    state.accent_progress,
                    state.probability_progress,
                    *state.effects.background_offset,
                    *state.effects.grid_offset,
                    *state.effects.surface_offset,
                    *state.effects.text_offset,
                    state.effects.camera_scale,
                    state.effects.light_sweep_progress,
                    state.effects.crest_scale,
                    *state.effects.crest_offset,
                    *state.effects.ball_position,
                    state.effects.ball_progress,
                    state.effects.ball_opacity,
                    state.effects.accent_progress,
                )
                self.assertTrue(all(math.isfinite(value) for value in numeric))

    def test_first_second_has_visible_brand_and_match_identity(self):
        brand = motion_state(self.timeline.scenes[0], 500)
        match = motion_state(self.timeline.scenes[1], 100)
        self.assertGreater(brand.opacity * brand.primary_progress, 0.9)
        self.assertGreater(match.opacity, 0)

    def test_crest_entrance_completes_deterministically(self):
        match = self.timeline.scenes[1]
        state = motion_state(match, 1300)
        self.assertEqual((state.primary_progress, state.secondary_progress), (1.0, 1.0))
        self.assertEqual(state, motion_state(match, 1300))


class EffectStateTests(SimpleTestCase):
    def setUp(self):
        self.timeline = build_timeline(
            render_content(
                signals=(
                    RenderSignal("Primary", 0.68),
                    RenderSignal("Support", 0.61),
                )
            )
        )

    def test_parallax_is_deterministic_bounded_and_continuous(self):
        scene = self.timeline.scenes[2]
        first = motion_state(scene, 1500).effects
        repeated = motion_state(scene, 1500).effects
        later = motion_state(scene, 3000).effects
        self.assertEqual(first, repeated)
        self.assertNotEqual(first.background_offset, later.background_offset)
        self.assertNotEqual(first.grid_offset, later.grid_offset)
        self.assertTrue(all(abs(value) <= 12.0 for value in first.background_offset))
        self.assertTrue(all(abs(value) <= 18.0 for value in first.grid_offset))

    def test_camera_and_crest_micro_motion_are_bounded(self):
        scene = self.timeline.scenes[1]
        states = [motion_state(scene, local).effects for local in range(0, scene.duration_ms + 1, 100)]
        self.assertTrue(all(1.0 <= state.camera_scale <= CAMERA_ZOOM_MAX for state in states))
        self.assertTrue(all(1.0 <= state.crest_scale <= CREST_BREATHE_SCALE for state in states))
        self.assertTrue(all(abs(value) <= 4.0 for state in states for value in state.crest_offset))
        self.assertGreater(len({round(state.crest_scale, 6) for state in states}), 1)

    def test_light_sweep_has_exact_semantic_window(self):
        match = self.timeline.scenes[1]
        self.assertEqual(motion_state(match, 2100).effects.light_sweep_progress, 0.0)
        self.assertEqual(motion_state(match, 3000).effects.light_sweep_progress, 1.0)
        self.assertEqual(
            motion_state(match, 2550).effects.light_sweep_progress,
            motion_state(match, 2550).effects.light_sweep_progress,
        )

    def test_tactical_positions_are_deterministic_and_move(self):
        scene = self.timeline.scenes[1]
        first = tactical_dot_positions(scene, 500)
        repeated = tactical_dot_positions(scene, 500)
        later = tactical_dot_positions(scene, 1500)
        self.assertEqual(first, repeated)
        self.assertNotEqual(first, later)
        self.assertTrue(all(0.0 <= dot.x <= 1.0 and 0.0 <= dot.y <= 1.0 for dot in first))

    def test_quadratic_ball_trajectory_has_exact_endpoints(self):
        start = (10.0, 20.0)
        control = (50.0, 5.0)
        end = (90.0, 40.0)
        self.assertEqual(ball_position(0.0, start, control, end), start)
        self.assertEqual(ball_position(1.0, start, control, end), end)
        self.assertEqual(
            ball_position(0.5, start, control, end),
            ball_position(0.5, start, control, end),
        )

    def test_transition_motion_is_present_at_scene_edges(self):
        scene = self.timeline.scenes[2]
        self.assertGreater(motion_state(scene, 200).effects.transition_in_progress, 0.0)
        self.assertGreater(
            motion_state(scene, scene.duration_ms - 200).effects.transition_out_progress,
            0.0,
        )


class ReadabilityHoldTests(SimpleTestCase):
    def setUp(self):
        self.timeline = build_timeline(
            render_content(
                signals=(
                    RenderSignal("Primary", 0.68),
                    RenderSignal("Support one", 0.61),
                    RenderSignal("Support two", 0.57),
                )
            )
        )

    def test_major_scenes_have_explicit_final_state_holds(self):
        match, primary, support, cta = (
            self.timeline.scenes[1],
            self.timeline.scenes[2],
            self.timeline.scenes[3],
            self.timeline.scenes[-1],
        )
        self.assertGreaterEqual(readable_hold_ms(match), 1500)
        self.assertGreaterEqual(readable_hold_ms(primary), 2000)
        self.assertGreaterEqual(readable_hold_ms(support), 1500)
        self.assertGreaterEqual(readable_hold_ms(cta), 1000)
        self.assertEqual(
            [final_state_start_ms(scene) for scene in (match, primary, support, cta)],
            [1800, 2100, 1800, 1500],
        )

    def test_final_probability_remains_exact_through_primary_hold(self):
        primary = self.timeline.scenes[2]
        expected_percentage = probability_percentage(primary.probability)
        for local_ms in (2100, 3000, primary.duration_ms - SCENE_TRANSITION_MS):
            state = motion_state(primary, local_ms)
            self.assertEqual(state.probability_progress, primary.probability)
            self.assertEqual(state.displayed_percentage, expected_percentage)

    def test_supporting_probability_has_stable_readable_hold(self):
        support = self.timeline.scenes[3]
        at_start = motion_state(support, final_state_start_ms(support))
        during_hold = motion_state(support, final_state_start_ms(support) + 900)
        self.assertEqual(at_start.probability_progress, support.probability)
        self.assertEqual(during_hold.probability_progress, support.probability)


class LayoutTests(SimpleTestCase):
    def test_rendered_frame_is_1080_by_1920(self):
        scene = build_timeline(render_content()).scenes[0]
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "frame.png"
            render_scene_frame(scene, output)
            with Image.open(output) as image:
                self.assertEqual(image.size, (1080, 1920))

    def test_long_team_names_fit_logical_bounds(self):
        image = Image.new("RGB", (FRAME_WIDTH, FRAME_HEIGHT))
        draw = ImageDraw.Draw(image)
        bounds = Bounds(SIDE_SAFE + 70, 470, FRAME_WIDTH - SIDE_SAFE - 70, 1120)
        fitted = fit_text(
            draw,
            "The Extremely Long Synthetic Association Football Club Name\nvs\nAnother Very Long Synthetic United Football Club Name",
            bounds,
            max_size=94,
            min_size=42,
            max_lines=7,
        )
        self.assertLessEqual(len(fitted.lines), 7)
        self.assertGreaterEqual(fitted.bounds.left, SIDE_SAFE)
        self.assertLessEqual(fitted.bounds.right, FRAME_WIDTH - SIDE_SAFE)

    def test_probability_maps_to_bar_width(self):
        self.assertEqual(probability_bar_width(0, 724), 0)
        self.assertEqual(probability_bar_width(0.5, 724), 362)
        self.assertEqual(probability_bar_width(1, 724), 724)
        self.assertEqual(probability_percentage(0.625), 63)

    def test_invalid_probability_is_rejected(self):
        for probability in (-0.01, 1.01, True, "0.5"):
            with self.subTest(probability=probability), self.assertRaises(ValueError):
                probability_bar_width(probability, 724)

    def test_safe_margins_are_semantic_and_respected(self):
        self.assertEqual(SAFE_BOUNDS.top, TOP_SAFE)
        self.assertEqual(SAFE_BOUNDS.bottom, FRAME_HEIGHT - BOTTOM_SAFE)
        self.assertEqual(SAFE_BOUNDS.left, SIDE_SAFE)
        self.assertEqual(SAFE_BOUNDS.right, FRAME_WIDTH - SIDE_SAFE)

    def test_same_input_produces_same_layout_model(self):
        image = Image.new("RGB", (FRAME_WIDTH, FRAME_HEIGHT))
        draw = ImageDraw.Draw(image)
        bounds = Bounds(120, 400, 960, 1000)
        args = (draw, "A deterministic headline with wrapping", bounds)
        first = fit_text(*args, max_size=90, min_size=42, max_lines=5)
        second = fit_text(*args, max_size=90, min_size=42, max_lines=5)
        self.assertEqual(first, second)

    def test_semantic_typographic_hierarchy_exists(self):
        roles = ("brand", "headline", "probability", "supporting", "cta")
        self.assertTrue(all(getattr(TYPOGRAPHY, role) > 0 for role in roles))
        self.assertGreater(TYPOGRAPHY.brand, TYPOGRAPHY.headline)
        self.assertGreater(TYPOGRAPHY.probability, TYPOGRAPHY.supporting)

    def test_motion_render_handles_long_teams_tournament_and_market(self):
        content = RenderContent(
            content_type="prediction_of_day",
            title="Synthetic long text",
            hook="A deterministic long-text renderer fixture.",
            script_text="Synthetic script.",
            match=RenderMatch(
                home_team="The Extremely Long Synthetic Association Football Club Name",
                away_team="Another Very Long Synthetic United Football Club Name",
                tournament="The International Synthetic Demonstration Championship Tournament",
                kickoff_at="2026-09-03T18:00:00Z",
            ),
            context="Synthetic context.",
            cta="See the full match analysis in Magicscore.",
            signals=(
                RenderSignal(
                    "Both extremely long synthetic team names to score at least one goal — Yes",
                    0.68,
                ),
            ),
        )
        timeline = build_timeline(content)
        samples = (timeline.scenes[1], timeline.scenes[2])
        with tempfile.TemporaryDirectory() as directory:
            for index, scene in enumerate(samples):
                output = Path(directory) / f"long-{index}.png"
                render_scene_frame(scene, output, state=motion_state(scene, 2200))
                with Image.open(output) as image:
                    self.assertEqual(image.size, (FRAME_WIDTH, FRAME_HEIGHT))

    def test_same_scene_time_produces_identical_pixels(self):
        scene = build_timeline(
            render_content(signals=(RenderSignal("North City win", 0.68),))
        ).scenes[2]
        state = motion_state(scene, 1500)
        with tempfile.TemporaryDirectory() as directory:
            first = Path(directory) / "first.png"
            second = Path(directory) / "second.png"
            render_scene_frame(scene, first, state=state)
            render_scene_frame(scene, second, state=state)
            self.assertEqual(
                hashlib.sha256(first.read_bytes()).digest(),
                hashlib.sha256(second.read_bytes()).digest(),
            )

    def test_different_times_in_same_scene_produce_visible_motion(self):
        scene = build_timeline(
            render_content(signals=(RenderSignal("North City win", 0.68),))
        ).scenes[2]
        with tempfile.TemporaryDirectory() as directory:
            first = Path(directory) / "first.png"
            second = Path(directory) / "second.png"
            render_scene_frame(scene, first, state=motion_state(scene, 2500))
            render_scene_frame(scene, second, state=motion_state(scene, 4000))
            self.assertNotEqual(
                hashlib.sha256(first.read_bytes()).digest(),
                hashlib.sha256(second.read_bytes()).digest(),
            )

    def test_render_local_crest_sources_are_decoded_once(self):
        scene = build_timeline(render_content()).scenes[1]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            home = root / "home.png"
            away = root / "away.png"
            Image.new("RGBA", (160, 240), (10, 120, 220, 255)).save(home)
            Image.new("RGBA", (240, 160), (150, 45, 210, 255)).save(away)
            assets = RenderAssetBundle(
                RenderCrestAsset(home, "0" * 64),
                RenderCrestAsset(away, "1" * 64),
            )
            renderer = FrameRenderer(assets=assets)
            real_open = Image.open
            with patch("content_engine.rendering.frames.Image.open", side_effect=real_open) as opened:
                renderer.render(scene, motion_state(scene, 2200), root / "first.png")
                renderer.render(scene, motion_state(scene, 2800), root / "second.png")
            self.assertEqual(opened.call_count, 2)
            self.assertEqual(set(renderer._crest_images), {"home", "away"})

    def test_match_has_two_safe_crest_placements_and_preserves_aspect(self):
        home, away = match_crest_placements()
        self.assertLess(home.right, away.left)
        for bounds in (home, away):
            self.assertGreaterEqual(bounds.left, SIDE_SAFE)
            self.assertLessEqual(bounds.right, FRAME_WIDTH - SIDE_SAFE)
        self.assertEqual(contained_size((200, 400), home), (150, 300))

    def test_pitch_and_football_geometry_are_deterministic(self):
        self.assertGreaterEqual(PITCH_BOUNDS.left, 0)
        self.assertLessEqual(PITCH_BOUNDS.right, FRAME_WIDTH)
        points = [football_trajectory(value) for value in (0, 0.5, 1)]
        self.assertEqual(points, [football_trajectory(value) for value in (0, 0.5, 1)])
        self.assertLess(points[1][1], points[0][1])

    def test_structured_team_metadata_controls_contextual_crest(self):
        content = RenderContent(
            content_type="prediction_of_day",
            title="North City vs South United",
            hook="Hook",
            script_text="Script",
            match=RenderMatch("North City", "South United", "League", "2026-09-03T18:00:00Z"),
            context="Context",
            cta="CTA",
            signals=(
                RenderSignal("Team-specific label", 0.61, team="North City"),
                RenderSignal("Neutral label", 0.57),
            ),
        )
        timeline = build_timeline(content)
        self.assertEqual(timeline.scenes[2].crest_role, "home")
        self.assertEqual(timeline.scenes[3].crest_role, "both")


class PresentationTests(SimpleTestCase):
    def test_utc_kickoff_is_human_and_unambiguous(self):
        rendered = format_kickoff("2026-09-01T18:30:00+00:00")
        self.assertEqual(rendered, "1 Sep • 18:30 UTC")
        self.assertNotIn("2026-09-01T", rendered)
        self.assertNotIn("+00:00", rendered)

    def test_explicit_kyiv_timezone_and_dst_are_zoneinfo_driven(self):
        context = RenderPresentationContext("Europe/Kyiv")
        self.assertEqual(
            format_kickoff("2026-09-01T18:30:00Z", context),
            "1 Sep • 21:30 Kyiv",
        )
        self.assertEqual(
            format_kickoff("2026-12-01T18:30:00Z", context),
            "1 Dec • 20:30 Kyiv",
        )

    def test_invalid_timezone_is_rejected(self):
        with self.assertRaises(PresentationError):
            format_kickoff(
                "2026-09-01T18:30:00Z",
                RenderPresentationContext("Mars/Olympus"),
            )


class ColorTokenTests(SimpleTestCase):
    def test_fc005b_palette_is_semantic_distinct_and_brighter(self):
        roles = (
            COLORS.background,
            COLORS.surface,
            COLORS.accent_primary,
            COLORS.accent_secondary,
            COLORS.football_green,
        )
        self.assertEqual(len(set(roles)), len(roles))
        old_background = (8, 13, 25)
        luminance = lambda color: sum(channel * weight for channel, weight in zip(color, (0.2126, 0.7152, 0.0722)))
        self.assertGreater(luminance(COLORS.background), luminance(old_background))


class RenderInputTests(TestCase):
    def create_item(self, *, status=ContentItem.Status.READY, payload=None, **overrides):
        fields = {
            "content_key": f"render-input:{ContentItem.objects.count()}",
            "content_type": ContentItem.ContentType.PREDICTION_OF_DAY,
            "status": status,
            "title": "North City vs South United",
            "hook": "A synthetic match preview for renderer testing.",
            "script_text": "A deterministic synthetic script used only by renderer tests.",
            "structured_payload": payload if payload is not None else content_payload(),
            "payload_version": "content.v1",
        }
        fields.update(overrides)
        return ContentItem.objects.create(**fields)

    def test_only_ready_items_are_accepted(self):
        for status in (
            ContentItem.Status.DRAFT,
            ContentItem.Status.FAILED,
            ContentItem.Status.PUBLISHED,
        ):
            with self.subTest(status=status):
                item = self.create_item(status=status, content_key=f"status:{status}")
                with self.assertRaises(RenderInputError):
                    validate_content_item(item)

    def test_wrong_payload_versions_are_rejected(self):
        item = self.create_item(payload_version="content.v2")
        with self.assertRaises(RenderInputError):
            validate_content_item(item)
        item.payload_version = "content.v1"
        item.structured_payload["version"] = "content.v2"
        with self.assertRaises(RenderInputError):
            validate_content_item(item)

    def test_malformed_payload_and_probability_are_rejected(self):
        item = self.create_item()
        del item.structured_payload["generator"]
        with self.assertRaises(RenderInputError):
            validate_content_item(item)
        item = self.create_item(content_key="bad-probability")
        item.structured_payload["prediction"]["signals"][0]["probability"] = 1.1
        with self.assertRaises(RenderInputError):
            validate_content_item(item)

    def test_renderer_queries_no_match_or_prediction_table(self):
        item = self.create_item()
        with tempfile.TemporaryDirectory() as root, patch(
            "content_engine.rendering.renderer.render_timeline_frames", return_value=[]
        ), patch(
            "content_engine.rendering.renderer.resolve_team_crests",
            return_value=RenderAssetBundle(
                RenderCrestAsset(Path(root) / "home.png", "0" * 64),
                RenderCrestAsset(Path(root) / "away.png", "1" * 64),
            ),
        ), patch(
            "content_engine.rendering.renderer.encode_frame_sequence",
            side_effect=lambda _frames, output, **_kwargs: (
                Path(output).parent.mkdir(parents=True, exist_ok=True),
                Path(output).write_bytes(b"synthetic-mp4"),
            ),
        ), patch(
            "content_engine.rendering.renderer.probe_video",
            return_value=VideoMetadata(1080, 1920, 30.0, 20400, "h264", 0, "yuv420p"),
        ), CaptureQueriesContext(connection) as queries:
            render_vertical_video(
                item,
                render_key="render:no-upstream-query",
                artifact_root=root,
                now=datetime(2026, 9, 1, tzinfo=timezone.utc),
            )
        sql = " ".join(query["sql"].lower() for query in queries.captured_queries)
        self.assertNotIn("football_match", sql)
        self.assertNotIn("predictions_predictionsnapshot", sql)

    def test_provider_identity_is_not_required(self):
        item = self.create_item(
            payload=content_payload(prediction=False),
            content_type=ContentItem.ContentType.MATCH_PREVIEW,
        )
        validated = validate_content_item(item)
        self.assertEqual(validated.match.home_team, "North City")
        self.assertNotIn("provider", item.structured_payload)


class FFmpegWrapperTests(SimpleTestCase):
    def _files(self, directory):
        first = Path(directory) / "scene-000.png"
        second = Path(directory) / "scene-001.png"
        first.write_bytes(b"png")
        second.write_bytes(b"png")
        return [first, second]

    def _motion_files(self, directory):
        files = []
        for index in range(2):
            path = Path(directory) / f"frame-{index:06d}.png"
            path.write_bytes(b"png")
            files.append(path)
        return files

    def test_subprocess_uses_argument_list_and_shell_false(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "video.mp4"

            def completed(args, **kwargs):
                Path(args[-1]).write_bytes(b"mp4")
                return SimpleNamespace(returncode=0, stderr="", stdout="")

            with patch("subprocess.run", side_effect=completed) as run:
                encode_scenes(self._files(directory), [1000, 1000], output)
            args, kwargs = run.call_args
            self.assertIsInstance(args[0], list)
            self.assertIs(kwargs["shell"], False)

    def test_motion_sequence_has_exact_frame_limit_and_no_audio(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "motion.mp4"

            def completed(args, **kwargs):
                Path(args[-1]).write_bytes(b"mp4")
                return SimpleNamespace(returncode=0, stderr="", stdout="")

            with patch("subprocess.run", side_effect=completed) as run:
                encode_frame_sequence(self._motion_files(directory), output)
            args, kwargs = run.call_args
            command = args[0]
            self.assertEqual(command[command.index("-frames:v") + 1], "2")
            self.assertIn("-an", command)
            self.assertIn("yuv420p", command)
            self.assertIs(kwargs["shell"], False)

    def test_motion_sequence_rejects_missing_frame_interval(self):
        with tempfile.TemporaryDirectory() as directory:
            first = Path(directory) / "frame-000000.png"
            third = Path(directory) / "frame-000002.png"
            first.write_bytes(b"png")
            third.write_bytes(b"png")
            with self.assertRaisesRegex(MediaToolError, "consecutive"):
                encode_frame_sequence([first, third], Path(directory) / "motion.mp4")

    def test_nonzero_exit_is_controlled(self):
        with tempfile.TemporaryDirectory() as directory, patch(
            "subprocess.run",
            return_value=SimpleNamespace(returncode=1, stderr="encoding failed", stdout=""),
        ):
            with self.assertRaises(MediaToolError):
                encode_scenes(
                    self._files(directory),
                    [1000, 1000],
                    Path(directory) / "video.mp4",
                )

    def test_timeout_is_controlled(self):
        with tempfile.TemporaryDirectory() as directory, patch(
            "subprocess.run", side_effect=subprocess.TimeoutExpired("ffmpeg", 1)
        ):
            with self.assertRaisesRegex(MediaToolError, "timed out"):
                encode_scenes(
                    self._files(directory),
                    [1000, 1000],
                    Path(directory) / "video.mp4",
                )

    def test_arbitrary_url_input_is_rejected(self):
        with self.assertRaisesRegex(MediaToolError, "local"):
            encode_scenes(
                ["https://example.invalid/scene.png"],
                [1000],
                "video.mp4",
            )


class ArtifactAndLifecycleTests(TestCase):
    def create_item(self, *, key):
        return ContentItem.objects.create(
            content_key=key,
            content_type=ContentItem.ContentType.PREDICTION_OF_DAY,
            status=ContentItem.Status.READY,
            title="North City vs South United",
            hook="A synthetic match preview for renderer testing.",
            script_text="A deterministic synthetic script used only by renderer tests.",
            structured_payload=content_payload(),
            payload_version="content.v1",
        )

    def render_mocked(self, item, *, render_key, root):
        def encode(_frames, output, **_kwargs):
            Path(output).parent.mkdir(parents=True, exist_ok=True)
            Path(output).write_bytes(b"synthetic-mp4-artifact")

        with patch(
            "content_engine.rendering.renderer.render_timeline_frames", return_value=[]
        ), patch(
            "content_engine.rendering.renderer.resolve_team_crests",
            return_value=RenderAssetBundle(
                RenderCrestAsset(Path(root) / "home.png", "0" * 64),
                RenderCrestAsset(Path(root) / "away.png", "1" * 64),
            ),
        ), patch(
            "content_engine.rendering.renderer.encode_frame_sequence", side_effect=encode
        ), patch(
            "content_engine.rendering.renderer.probe_video",
            return_value=VideoMetadata(1080, 1920, 30.0, 20400, "h264", 0, "yuv420p"),
        ):
            return render_vertical_video(
                item,
                render_key=render_key,
                artifact_root=root,
                now=datetime(2026, 9, 1, tzinfo=timezone.utc),
            )

    def test_sha256_is_streamed_and_deterministic(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "artifact.mp4"
            path.write_bytes(b"deterministic file")
            expected = hashlib.sha256(b"deterministic file").hexdigest()
            self.assertEqual(sha256_file(path), expected)
            self.assertEqual(sha256_file(path), expected)

    def test_success_persists_relative_artifact_metadata(self):
        item = self.create_item(key="content:success")
        with tempfile.TemporaryDirectory() as root:
            render = self.render_mocked(item, render_key="render:success:1", root=root)
            self.assertEqual(render.status, ContentRender.Status.SUCCEEDED)
            self.assertFalse(Path(render.artifact_path).is_absolute())
            self.assertEqual((render.width, render.height, render.fps), (1080, 1920, 30.0))
            self.assertEqual(render.duration_ms, 20400)
            self.assertEqual(len(render.artifact_sha256), 64)
            self.assertIsNotNone(render.started_at)
            self.assertIsNotNone(render.finished_at)
            self.assertEqual(ContentItem.objects.get(pk=item.pk).status, ContentItem.Status.RENDERED)
            self.assertEqual(PublicationJob.objects.count(), 0)

    def test_failure_has_no_fake_metadata_and_item_is_rerenderable(self):
        item = self.create_item(key="content:failure")
        with tempfile.TemporaryDirectory() as root, patch(
            "content_engine.rendering.renderer.render_timeline_frames", return_value=[]
        ), patch(
            "content_engine.rendering.renderer.resolve_team_crests",
            return_value=RenderAssetBundle(
                RenderCrestAsset(Path(root) / "home.png", "0" * 64),
                RenderCrestAsset(Path(root) / "away.png", "1" * 64),
            ),
        ), patch(
            "content_engine.rendering.renderer.encode_frame_sequence",
            side_effect=MediaToolError("synthetic failure"),
        ):
            with self.assertRaises(RenderError) as raised:
                render_vertical_video(item, render_key="render:failure:1", artifact_root=root)
        render = ContentRender.objects.get(pk=raised.exception.render.pk)
        self.assertEqual(render.status, ContentRender.Status.FAILED)
        self.assertEqual(render.artifact_path, "")
        self.assertEqual(render.artifact_sha256, "")
        self.assertIsNone(render.width)
        self.assertIsNone(render.duration_ms)
        self.assertEqual(ContentItem.objects.get(pk=item.pk).status, ContentItem.Status.READY)

    def test_missing_mandatory_crests_are_audited_and_rerenderable(self):
        item = self.create_item(key="content:missing-crests")
        item.structured_payload["match"].update(home_team_id=9001, away_team_id=9002)
        item.save()
        with self.assertRaisesRegex(RenderError, "MissingTeamCrest") as raised:
            render_vertical_video(item, render_key="render:missing-crests:1")
        render = ContentRender.objects.get(pk=raised.exception.render.pk)
        self.assertEqual(render.status, ContentRender.Status.FAILED)
        self.assertEqual(render.artifact_path, "")
        self.assertEqual(ContentItem.objects.get(pk=item.pk).status, ContentItem.Status.READY)

    def test_invalid_input_still_creates_a_failed_attempt(self):
        item = self.create_item(key="content:invalid")
        item.status = ContentItem.Status.DRAFT
        item.save()
        with self.assertRaises(RenderError):
            render_vertical_video(item, render_key="render:invalid:1")
        render = ContentRender.objects.get(render_key="render:invalid:1")
        self.assertEqual(render.status, ContentRender.Status.FAILED)
        self.assertEqual(item.status, ContentItem.Status.DRAFT)

    def test_multiple_attempts_remain_auditable(self):
        item = self.create_item(key="content:retry")
        with tempfile.TemporaryDirectory() as root, patch(
            "content_engine.rendering.renderer.render_timeline_frames", return_value=[]
        ), patch(
            "content_engine.rendering.renderer.encode_frame_sequence",
            side_effect=MediaToolError("first"),
        ):
            with self.assertRaises(RenderError):
                render_vertical_video(item, render_key="render:retry:1", artifact_root=root)
        with tempfile.TemporaryDirectory() as root:
            second = self.render_mocked(item, render_key="render:retry:2", root=root)
        self.assertEqual(item.renders.count(), 2)
        self.assertEqual(second.status, ContentRender.Status.SUCCEEDED)

    def test_successful_render_key_is_idempotent_and_not_overwritten(self):
        item = self.create_item(key="content:idempotent")
        with tempfile.TemporaryDirectory() as root:
            first = self.render_mocked(item, render_key="render:idempotent:1", root=root)
            second = render_vertical_video(
                item,
                render_key="render:idempotent:1",
                artifact_root=root,
            )
        self.assertEqual(first.pk, second.pk)
        self.assertEqual(ContentRender.objects.count(), 1)

    def test_renderer_identity_is_explicit(self):
        item = self.create_item(key="content:identity")
        with tempfile.TemporaryDirectory() as root:
            render = self.render_mocked(item, render_key="render:identity:1", root=root)
        self.assertEqual(render.renderer_name, RENDERER_NAME)
        self.assertEqual(render.renderer_version, RENDERER_VERSION)
        self.assertEqual(RENDERER_VERSION, "fc007b2.visual.v1")


class RenderingBoundaryTests(SimpleTestCase):
    def test_rendering_imports_no_upstream_or_external_clients(self):
        package = Path(__file__).resolve().parents[2] / "content_engine" / "rendering"
        forbidden = ("football", "predictions", "data_collector", "openai", "telegram")
        violations = []
        for path in package.glob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                modules = []
                if isinstance(node, ast.Import):
                    modules = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom) and node.module:
                    modules = [node.module]
                for module in modules:
                    if module.startswith(forbidden):
                        violations.append(f"{path.name}: {module}")
        self.assertEqual(violations, [])

    def test_rendering_source_has_no_network_or_shell_escape_markers(self):
        package = Path(__file__).resolve().parents[2] / "content_engine" / "rendering"
        forbidden = (
            "shell" + "=True",
            "http" + "://",
            "https" + "://",
            "oauth",
            "access_" + "token",
            "refresh_" + "token",
        )
        violations = []
        for path in package.glob("*.py"):
            source = path.read_text(encoding="utf-8").lower()
            for marker in forbidden:
                if marker.lower() in source:
                    violations.append(f"{path.name}: {marker}")
        self.assertEqual(violations, [])
    final_state_start_ms,
