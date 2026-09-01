"""Opt-in real FFmpeg render; intentionally excluded from the normal safe suite."""

from datetime import datetime, timezone
from pathlib import Path
import shutil
import tempfile

from django.test import TestCase

from content_engine.models import ContentItem
from content_engine.rendering.ffmpeg import probe_video
from content_engine.rendering.renderer import render_vertical_video, sha256_file
from tests.safe.test_content_rendering import content_payload


class RealVerticalRenderTests(TestCase):
    def test_real_synthetic_content_renders_and_probes(self):
        if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
            self.skipTest("Local ffmpeg and ffprobe are required.")
        item = ContentItem.objects.create(
            content_key="integration:fc004:synthetic",
            content_type=ContentItem.ContentType.MATCH_PREVIEW,
            status=ContentItem.Status.READY,
            title="North City vs South United",
            hook="A synthetic match preview for renderer validation.",
            script_text="A deterministic synthetic script used only for local validation.",
            structured_payload=content_payload(prediction=False),
            payload_version="content.v1",
        )
        with tempfile.TemporaryDirectory() as root:
            render = render_vertical_video(
                item,
                render_key="render:integration:fc004:1",
                artifact_root=root,
                now=datetime(2026, 9, 1, tzinfo=timezone.utc),
            )
            artifact = Path(root) / render.artifact_path
            metadata = probe_video(artifact)
            self.assertEqual((metadata.width, metadata.height), (1080, 1920))
            self.assertEqual(metadata.codec, "h264")
            self.assertAlmostEqual(metadata.fps, 30.0, places=2)
            self.assertGreater(metadata.duration_ms, 0)
            self.assertEqual(render.artifact_sha256, sha256_file(artifact))
            print(
                "FC004_REAL_RENDER "
                f"resolution={metadata.width}x{metadata.height} "
                f"codec={metadata.codec} fps={metadata.fps:g} "
                f"duration_ms={metadata.duration_ms} "
                f"sha256={render.artifact_sha256}"
            )
