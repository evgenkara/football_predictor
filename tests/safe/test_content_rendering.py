import ast
from datetime import datetime, timezone
import hashlib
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
    FRAME_HEIGHT,
    FRAME_WIDTH,
    SIDE_SAFE,
    TOP_SAFE,
)
from content_engine.rendering.ffmpeg import (
    MediaToolError,
    VideoMetadata,
    encode_scenes,
)
from content_engine.rendering.frames import (
    probability_bar_width,
    probability_percentage,
    render_scene_frame,
)
from content_engine.rendering.layout import Bounds, SAFE_BOUNDS, fit_text
from content_engine.rendering.models import RenderContent, RenderMatch, RenderSignal, SceneType
from content_engine.rendering.renderer import (
    RENDERER_NAME,
    RENDERER_VERSION,
    RenderError,
    render_vertical_video,
    sha256_file,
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
        self.assertEqual(first.duration_ms, 16000)

    def test_missing_supporting_signals_are_skipped(self):
        timeline = build_timeline(
            render_content(signals=(RenderSignal("North City win", 0.61),))
        )
        self.assertNotIn(SceneType.SUPPORTING_SIGNAL, [s.scene_type for s in timeline.scenes])
        self.assertEqual(timeline.duration_ms, 15000)

    def test_payload_order_is_preserved(self):
        signals = (RenderSignal("First", 0.51), RenderSignal("Second", 0.91))
        timeline = build_timeline(render_content(signals=signals))
        self.assertEqual(timeline.scenes[2].headline, "First")
        self.assertEqual(timeline.scenes[3].headline, "Second")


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
            "content_engine.rendering.renderer.render_scene_frame"
        ), patch(
            "content_engine.rendering.renderer.encode_scenes",
            side_effect=lambda _frames, _durations, output, **_kwargs: (
                Path(output).parent.mkdir(parents=True, exist_ok=True),
                Path(output).write_bytes(b"synthetic-mp4"),
            ),
        ), patch(
            "content_engine.rendering.renderer.probe_video",
            return_value=VideoMetadata(1080, 1920, 30.0, 21000, "h264"),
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
        def encode(_frames, _durations, output, **_kwargs):
            Path(output).parent.mkdir(parents=True, exist_ok=True)
            Path(output).write_bytes(b"synthetic-mp4-artifact")

        with patch("content_engine.rendering.renderer.render_scene_frame"), patch(
            "content_engine.rendering.renderer.encode_scenes", side_effect=encode
        ), patch(
            "content_engine.rendering.renderer.probe_video",
            return_value=VideoMetadata(1080, 1920, 30.0, 21000, "h264"),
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
            self.assertEqual(render.duration_ms, 21000)
            self.assertEqual(len(render.artifact_sha256), 64)
            self.assertIsNotNone(render.started_at)
            self.assertIsNotNone(render.finished_at)
            self.assertEqual(ContentItem.objects.get(pk=item.pk).status, ContentItem.Status.RENDERED)
            self.assertEqual(PublicationJob.objects.count(), 0)

    def test_failure_has_no_fake_metadata_and_item_is_rerenderable(self):
        item = self.create_item(key="content:failure")
        with tempfile.TemporaryDirectory() as root, patch(
            "content_engine.rendering.renderer.render_scene_frame"
        ), patch(
            "content_engine.rendering.renderer.encode_scenes",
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
            "content_engine.rendering.renderer.render_scene_frame"
        ), patch(
            "content_engine.rendering.renderer.encode_scenes", side_effect=MediaToolError("first")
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
