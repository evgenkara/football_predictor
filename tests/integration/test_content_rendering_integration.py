"""Opt-in FC-005C motion-effects render; excluded from the normal safe suite."""

from datetime import datetime, timezone
from pathlib import Path
import shutil
import tempfile

from django.test import TestCase
from PIL import Image, ImageDraw, ImageFont

from content_engine.assets.service import register_team_crest
from content_engine.audio.renderer import render_audiovisual_video
from content_engine.models import ContentItem
from content_engine.rendering.ffmpeg import probe_video
from content_engine.rendering.renderer import render_vertical_video, sha256_file
from football.models import Match, Season, Team, Tournament
from tests.safe.test_content_rendering import content_payload


def create_synthetic_crest(path, *, initials, primary, secondary):
    image = Image.new("RGBA", (420, 500), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    shield = ((42, 34), (378, 34), (378, 290), (210, 464), (42, 290))
    draw.polygon(shield, fill=primary, outline=(238, 252, 255, 255), width=12)
    draw.polygon(((78, 74), (342, 74), (342, 270), (210, 414), (78, 270)), fill=secondary)
    draw.line((78, 190, 342, 190), fill=(238, 252, 255, 220), width=10)
    font = ImageFont.truetype(
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 116
    )
    box = draw.textbbox((0, 0), initials, font=font)
    draw.text(
        ((420 - (box[2] - box[0])) / 2, 160),
        initials,
        font=font,
        fill=(255, 255, 255, 255),
    )
    image.save(path, format="PNG")


class RealVerticalRenderTests(TestCase):
    def test_real_synthetic_content_renders_and_probes(self):
        if not shutil.which("ffmpeg") or not shutil.which("ffprobe") or not shutil.which("espeak-ng"):
            self.skipTest("Local ffmpeg, ffprobe, and espeak-ng are required.")
        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root)
            asset_root = root_path / "assets"
            home = Team.objects.create(name="North City")
            away = Team.objects.create(name="South United")
            tournament = Tournament.objects.create(name="Demo League")
            season = Season.objects.create(tournament=tournament, name="2026/27")
            match = Match.objects.create(
                home_team=home,
                away_team=away,
                tournament=tournament,
                season=season,
                start_timestamp=datetime(2026, 9, 3, 18, 0, tzinfo=timezone.utc),
                status="scheduled",
            )
            home_source = root_path / "north-city-source.png"
            away_source = root_path / "south-united-source.png"
            create_synthetic_crest(
                home_source,
                initials="NC",
                primary=(15, 105, 210, 255),
                secondary=(20, 218, 238, 255),
            )
            create_synthetic_crest(
                away_source,
                initials="SU",
                primary=(109, 35, 190, 255),
                secondary=(225, 48, 166, 255),
            )
            home_asset = register_team_crest(
                team=home,
                source_path=home_source,
                source_name="fc005c-synthetic-demo",
                source_reference="procedurally generated NC shield",
                usage_approved=True,
                asset_root=asset_root,
            )
            away_asset = register_team_crest(
                team=away,
                source_path=away_source,
                source_name="fc005c-synthetic-demo",
                source_reference="procedurally generated SU shield",
                usage_approved=True,
                asset_root=asset_root,
            )
            payload = content_payload()
            payload["match"]["id"] = match.pk
            payload["match"]["tournament"] = tournament.name
            payload["prediction"]["signals"][1].update(
                market="total_goals", label="Over 2.5 goals", probability=0.61
            )
            payload["prediction"]["signals"][2].update(
                market="match_result",
                label="North City win",
                probability=0.52,
                team="North City",
            )
            payload["narrative"]["sections"].extend(
                [
                    {
                        "kind": "primary_signal",
                        "text": "The model probability for Both teams to score — Yes is 68%.",
                        "facts": [],
                    },
                    {
                        "kind": "supporting_signals",
                        "text": "Other published signals are Over 2.5 goals at 61% and North City win at 52%.",
                        "facts": [],
                    },
                    {
                        "kind": "cta",
                        "text": payload["cta"]["text"],
                        "facts": [],
                    },
                ]
            )
            item = ContentItem.objects.create(
                content_key="integration:fc005c:synthetic",
                content_type=ContentItem.ContentType.PREDICTION_OF_DAY,
                status=ContentItem.Status.READY,
                primary_match=match,
                title="North City vs South United",
                hook="A sharp data-led football matchup.",
                script_text="A deterministic synthetic script used only for local validation.",
                structured_payload=payload,
                payload_version="content.v1",
            )
            render = render_vertical_video(
                item,
                render_key="render:integration:fc005c:1",
                artifact_root=root,
                asset_root=asset_root,
                now=datetime(2026, 9, 1, tzinfo=timezone.utc),
            )
            artifact = Path(root) / render.artifact_path
            metadata = probe_video(artifact)
            self.assertEqual((metadata.width, metadata.height), (1080, 1920))
            self.assertEqual(metadata.codec, "h264")
            self.assertAlmostEqual(metadata.fps, 30.0, places=2)
            self.assertEqual(metadata.pixel_format, "yuv420p")
            self.assertEqual(metadata.duration_ms, 20400)
            self.assertEqual(metadata.audio_stream_count, 0)
            self.assertEqual(render.artifact_sha256, sha256_file(artifact))
            demo = (
                Path(__file__).resolve().parents[2]
                / "artifacts/content/demo/fc005c-motion-effects-demo.mp4"
            )
            demo.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(artifact, demo)
            print(
                "FC005C_REAL_RENDER "
                f"resolution={metadata.width}x{metadata.height} "
                f"codec={metadata.codec} pixel_format={metadata.pixel_format} "
                f"fps={metadata.fps:g} timeline_ms=20400 duration_ms={metadata.duration_ms} "
                f"audio_streams={metadata.audio_stream_count} "
                f"sha256={render.artifact_sha256} file_size={artifact.stat().st_size} "
                f"home_crest_sha256={home_asset.artifact_sha256} "
                f"away_crest_sha256={away_asset.artifact_sha256}"
            )

            final = render_audiovisual_video(
                item,
                source_render=render,
                render_key="render:integration:fc006:1",
                artifact_root=root,
                now=datetime(2026, 9, 2, tzinfo=timezone.utc),
                timeout=240,
                allow_prototype_music=True,
            )
            final_artifact = Path(root) / final.artifact_path
            final_metadata = probe_video(final_artifact)
            self.assertEqual((final_metadata.width, final_metadata.height), (1080, 1920))
            self.assertEqual(final_metadata.codec, "h264")
            self.assertEqual(final_metadata.pixel_format, "yuv420p")
            self.assertAlmostEqual(final_metadata.fps, 30.0, places=2)
            self.assertEqual(final_metadata.duration_ms, 20400)
            self.assertEqual(final_metadata.audio_stream_count, 1)
            self.assertEqual(final_metadata.audio_codec, "aac")
            self.assertEqual(final_metadata.audio_sample_rate, 48000)
            self.assertEqual(final_metadata.audio_channels, 1)
            self.assertEqual(final.artifact_sha256, sha256_file(final_artifact))

            demo_root = Path(__file__).resolve().parents[2] / "artifacts/content/demo"
            demo_root.mkdir(parents=True, exist_ok=True)
            final_demo = demo_root / "fc006-voice-caption-demo.mp4"
            shutil.copy2(final_artifact, final_demo)
            caption = next((root_path / "artifacts/content/captions").rglob("*.ass"))
            manifest = next((root_path / "artifacts/content/manifests").rglob("*.json"))
            shutil.copy2(caption, demo_root / "fc006-voice-caption-demo.ass")
            shutil.copy2(manifest, demo_root / "fc006-voice-caption-demo-manifest.json")
            print(
                "FC006_REAL_RENDER "
                f"resolution={final_metadata.width}x{final_metadata.height} "
                f"codec={final_metadata.codec} pixel_format={final_metadata.pixel_format} "
                f"fps={final_metadata.fps:g} duration_ms={final_metadata.duration_ms} "
                f"audio_codec={final_metadata.audio_codec} "
                f"audio_sample_rate={final_metadata.audio_sample_rate} "
                f"audio_channels={final_metadata.audio_channels} "
                f"audio_streams={final_metadata.audio_stream_count} "
                f"sha256={final.artifact_sha256} file_size={final_artifact.stat().st_size}"
            )
