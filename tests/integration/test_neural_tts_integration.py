"""Opt-in real FC-006B render using only local Chatterbox inference."""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import tempfile

from django.test import TestCase

from content_engine.audio.auditions import create_chatterbox_auditions
from content_engine.audio.profiles import (
    CHATTERBOX_AUDITION_PROFILES,
    PRODUCTION_CANDIDATE_VOICE_CONFIG,
)
from content_engine.audio.renderer import render_audiovisual_video
from content_engine.audio.tts import ChatterboxTtsBackend
from content_engine.models import ContentItem, ContentRender
from content_engine.rendering.ffmpeg import probe_video
from content_engine.rendering.renderer import sha256_file
from tests.safe.test_content_audio import audio_payload


class RealNeuralVoiceIntegrationTests(TestCase):
    def test_real_local_chatterbox_auditions_and_fc006b_video(self):
        if os.environ.get("RUN_NEURAL_TTS_INTEGRATION") != "1":
            self.skipTest("Set RUN_NEURAL_TTS_INTEGRATION=1 for local neural inference.")
        stock_manifest = os.environ.get("FC007A_STOCK_MUSIC_MANIFEST")
        if not stock_manifest:
            self.skipTest("Set FC007A_STOCK_MUSIC_MANIFEST to an approved local stock manifest.")
        repo = Path(__file__).resolve().parents[2]
        source_demo = repo / "artifacts/content/demo/fc005c-motion-effects-demo.mp4"
        if not source_demo.is_file():
            self.skipTest("The accepted FC-005C synthetic source video is missing.")

        payload = audio_payload()
        payload["match"]["tournament"] = "Demo League"
        payload["prediction"]["signals"][1].update(
            market="total_goals", label="Over 2.5 goals", probability=0.61
        )
        payload["prediction"]["signals"][2].update(
            market="match_result", label="North City win", probability=0.52,
            team="North City",
        )
        item = ContentItem.objects.create(
            content_key="integration:fc006b:synthetic",
            content_type=ContentItem.ContentType.PREDICTION_OF_DAY,
            status=ContentItem.Status.RENDERED,
            title="North City vs South United",
            hook="A sharp data-led football matchup.",
            script_text="A deterministic synthetic script used only for local validation.",
            structured_payload=payload,
            payload_version="content.v1",
        )

        audition_root = repo / "artifacts/content/demo/voice-auditions"
        audition_paths = tuple(
            audition_root / f"fc006b-chatterbox-{label}.wav"
            for label, _config in CHATTERBOX_AUDITION_PROFILES
        )
        audition_manifest = audition_root / "manifest.json"
        reuse_auditions = os.environ.get("REUSE_NEURAL_AUDITIONS") == "1"
        if not (
            reuse_auditions
            and audition_manifest.is_file()
            and all(path.is_file() for path in audition_paths)
        ):
            audition_backend = ChatterboxTtsBackend(
                PRODUCTION_CANDIDATE_VOICE_CONFIG, timeout=3600
            )
            audition_paths, audition_manifest = create_chatterbox_auditions(
                audition_root,
                backend=audition_backend,
                profiles=CHATTERBOX_AUDITION_PROFILES,
                replace_existing=True,
            )
        self.assertEqual(len(audition_paths), 3)
        self.assertTrue(all(path.is_file() for path in audition_paths))
        self.assertTrue(audition_manifest.is_file())

        with tempfile.TemporaryDirectory(prefix="fc006b-integration-") as root_name:
            root = Path(root_name)
            source_relative = Path("artifacts/content/demo/fc005c-motion-effects-demo.mp4")
            source_path = root / source_relative
            source_path.parent.mkdir(parents=True)
            shutil.copy2(source_demo, source_path)
            source_metadata = probe_video(source_path)
            source = ContentRender.objects.create(
                render_key="render:integration:fc005c:fc006b-source",
                content_item=item,
                status=ContentRender.Status.SUCCEEDED,
                renderer_name="magicscore_vertical",
                renderer_version="fc005c.v1",
                width=source_metadata.width,
                height=source_metadata.height,
                fps=source_metadata.fps,
                duration_ms=source_metadata.duration_ms,
                artifact_path=source_relative.as_posix(),
                artifact_sha256=sha256_file(source_path),
            )
            backend = ChatterboxTtsBackend(
                PRODUCTION_CANDIDATE_VOICE_CONFIG, timeout=3600
            )
            final = render_audiovisual_video(
                item,
                source_render=source,
                render_key="render:integration:fc006b:neural-candidate-a",
                artifact_root=root,
                tts_backend=backend,
                voice_config=PRODUCTION_CANDIDATE_VOICE_CONFIG,
                now=datetime(2026, 9, 2, tzinfo=timezone.utc),
                timeout=600,
                stock_music_manifest=stock_manifest,
                music_asset_root=repo,
            )
            final_path = root / final.artifact_path
            final_metadata = probe_video(final_path)
            self.assertEqual((final_metadata.width, final_metadata.height), (1080, 1920))
            self.assertEqual(final_metadata.codec, "h264")
            self.assertEqual(final_metadata.pixel_format, "yuv420p")
            self.assertAlmostEqual(final_metadata.fps, 30.0, places=2)
            self.assertEqual(final_metadata.duration_ms, source_metadata.duration_ms)
            self.assertEqual(final_metadata.audio_stream_count, 1)
            self.assertEqual(final_metadata.audio_codec, "aac")
            self.assertEqual(final_metadata.audio_sample_rate, 48_000)
            self.assertEqual(final_metadata.audio_channels, 1)

            output_demo = repo / "artifacts/content/demo/fc006b-neural-voice-demo.mp4"
            shutil.copy2(final_path, output_demo)
            generated_manifest = next(
                (root / "artifacts/content/manifests").rglob("*.json")
            )
            output_manifest = repo / "artifacts/content/demo/fc006b-neural-voice-demo-manifest.json"
            shutil.copy2(generated_manifest, output_manifest)
            manifest = json.loads(generated_manifest.read_text())
            print(
                "FC006B_REAL_RENDER "
                f"duration_ms={final_metadata.duration_ms} "
                f"sha256={sha256_file(output_demo)} size={output_demo.stat().st_size} "
                f"cues={json.dumps(manifest['cue_list'], sort_keys=True)}"
            )
