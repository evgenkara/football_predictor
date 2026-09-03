"""Opt-in local-only FC-007B.3D FakeTTS prototype generation."""

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from django.test import TestCase, override_settings
from PIL import Image, ImageDraw, ImageFont

from content_engine.assets.service import register_team_crest
from content_engine.audio.models import VoiceConfig
from content_engine.audio.renderer import manifest_logical_path, render_audiovisual_video
from content_engine.audio.tts import DeterministicFakeTtsBackend
from content_engine.generation import generate_round_in_60_content
from content_engine.models import ContentItem
from content_engine.opportunities import select_round_in_60
from content_engine.rendering.ffmpeg import probe_video
from content_engine.rendering.renderer import render_vertical_video, sha256_file
from content_engine.rendering.scenes import build_timeline
from content_engine.rendering.validation import validate_content_item
from football.models import Match, Season, Team, Tournament


def _synthetic_crest(path, initials, primary, secondary):
    image = Image.new("RGBA", (360, 420), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.polygon(
        ((34, 28), (326, 28), (326, 250), (180, 394), (34, 250)),
        fill=primary,
        outline=(246, 244, 226, 255),
        width=10,
    )
    draw.rectangle((78, 82, 282, 270), fill=secondary)
    font = ImageFont.truetype(
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        82,
    )
    box = draw.textbbox((0, 0), initials, font=font)
    draw.text(
        ((360 - box[2] + box[0]) / 2, 132),
        initials,
        font=font,
        fill=(255, 255, 255, 255),
    )
    image.save(path, format="PNG")


class Fc007b3dDemoIntegrationTests(TestCase):
    def _contact_sheet(self, video, timeline, destination, workspace):
        workspace.mkdir(parents=True, exist_ok=True)
        frames = []
        for index, scene in enumerate(timeline.scenes):
            frame = workspace / f"contact-{index}.png"
            timestamp_ms = scene.start_ms + min(
                scene.duration_ms - 100,
                max(2200, scene.duration_ms // 2),
            )
            result = subprocess.run(
                [
                    "ffmpeg",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-nostdin",
                    "-ss",
                    f"{timestamp_ms / 1000:.3f}",
                    "-i",
                    str(video),
                    "-frames:v",
                    "1",
                    "-vf",
                    "scale=270:480",
                    str(frame),
                ],
                capture_output=True,
                text=True,
                check=False,
                shell=False,
                timeout=120,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            with Image.open(frame) as source:
                frames.append(source.convert("RGB"))
        sheet = Image.new("RGB", (1080, 1440), (7, 11, 13))
        for index, frame in enumerate(frames):
            sheet.paste(frame, ((index % 4) * 270, (index // 4) * 480))
        sheet.save(destination, format="PNG")

    def test_generate_round_in_60_prototype(self):
        if os.environ.get("RUN_FC007B3D_DEMO") != "1":
            self.skipTest("Set RUN_FC007B3D_DEMO=1 for local prototype rendering.")
        if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
            self.skipTest("Local ffmpeg and ffprobe are required.")

        repo = Path(__file__).resolve().parents[2]
        tournament = Tournament.objects.create(
            name="Premier Demo League",
            country_code="GB",
        )
        season = Season.objects.create(tournament=tournament, name="2026/27")
        allowlist = override_settings(
            ROUND_IN_60_TOURNAMENT_ALLOWLIST=(tournament.pk,)
        )
        allowlist.enable()
        self.addCleanup(allowlist.disable)
        names = (
            "North City", "South United", "Riverside FC", "Capital Athletic",
            "Harbor Town", "Forest Rovers", "Eastborough", "West Vale",
            "Metro Stars", "Lakeside Albion", "Kingsport", "Old Town",
            "Union Park", "Coastal FC", "Redbridge", "Bluehaven",
            "Meadow Athletic", "Hill County", "Docklands", "Central Borough",
        )
        teams = [Team.objects.create(name=name) for name in names]
        scorelines = (
            (4, 0),
            (3, 3),
            (2, 1),
            (0, 2),
            (1, 1),
            (3, 1),
            (0, 1),
            (2, 2),
            (1, 0),
        )
        kickoff = datetime(2026, 8, 22, 12, 0, tzinfo=timezone.utc)
        for index, scores in enumerate(scorelines):
            Match.objects.create(
                home_team=teams[index * 2],
                away_team=teams[index * 2 + 1],
                tournament=tournament,
                season=season,
                start_timestamp=kickoff + timedelta(hours=index),
                status="finished",
                home_score=scores[0],
                away_score=scores[1],
                round_number=7,
            )
        Match.objects.create(
            home_team=teams[18],
            away_team=teams[19],
            tournament=tournament,
            season=season,
            start_timestamp=kickoff + timedelta(days=4),
            status="postponed",
            round_number=7,
        )

        with tempfile.TemporaryDirectory(prefix="fc007b3d-demo-") as root_name:
            root = Path(root_name)
            asset_root = root / "assets"
            asset_root.mkdir(parents=True)
            for index, team in enumerate(teams[:18]):
                source = root / f"crest-{index}.png"
                initials = "".join(part[0] for part in team.name.split())[:2]
                primary = (
                    (35 + index * 23) % 210,
                    (74 + index * 31) % 210,
                    (96 + index * 17) % 210,
                    255,
                )
                secondary = (
                    (182 + index * 13) % 255,
                    (128 + index * 19) % 255,
                    (48 + index * 29) % 255,
                    255,
                )
                _synthetic_crest(source, initials, primary, secondary)
                register_team_crest(
                    team=team,
                    source_path=source,
                    source_name="fc007b3d-synthetic-demo",
                    source_reference=f"procedurally generated {initials} shield",
                    usage_approved=True,
                    asset_root=asset_root,
                )

            selection = select_round_in_60(
                tournament=tournament,
                season=season,
                round_number=7,
            )
            generated = generate_round_in_60_content(selection)
            item = generated.content_item
            silent = render_vertical_video(
                item,
                render_key="fc007b3d-round-in-60:silent",
                artifact_root=root,
                asset_root=asset_root,
                now=datetime(2026, 9, 3, 9, tzinfo=timezone.utc),
                timeout=900,
            )
            voice = VoiceConfig("fake-test-tts", "synthetic", 165, 185)
            backend = DeterministicFakeTtsBackend(milliseconds_per_word=90)
            render_time = datetime(2026, 9, 3, 10, tzinfo=timezone.utc)
            render_key = "fc007b3d-round-in-60:prototype"
            final = render_audiovisual_video(
                item,
                source_render=silent,
                render_key=render_key,
                artifact_root=root,
                tts_backend=backend,
                voice_config=voice,
                now=render_time,
                timeout=900,
                allow_prototype_music=True,
            )
            demo_root = repo / "artifacts/content/demo"
            demo_root.mkdir(parents=True, exist_ok=True)
            destination = demo_root / "fc007b3d-round-in-60-prototype.mp4"
            shutil.copy2(root / final.artifact_path, destination)
            source_manifest = root / manifest_logical_path(
                item,
                render_key,
                render_time,
            )
            manifest_destination = (
                demo_root / "fc007b3d-round-in-60-prototype-manifest.json"
            )
            shutil.copy2(source_manifest, manifest_destination)
            manifest = json.loads(manifest_destination.read_text(encoding="utf-8"))
            self.assertTrue(manifest["voice_is_fake"])
            self.assertFalse(manifest["production_eligible"])

            content = validate_content_item(
                item,
                allowed_statuses=(ContentItem.Status.RENDERED,),
            )
            timeline = build_timeline(content)
            contact = demo_root / "fc007b3d-round-in-60-contact-sheet.png"
            self._contact_sheet(destination, timeline, contact, root / "contact")
            metadata = probe_video(destination)
            self.assertEqual((metadata.width, metadata.height), (1080, 1920))
            self.assertEqual((metadata.codec, metadata.pixel_format), ("h264", "yuv420p"))
            self.assertAlmostEqual(metadata.fps, 30.0, places=2)
            self.assertEqual(metadata.audio_stream_count, 1)
            self.assertEqual(metadata.audio_codec, "aac")
            self.assertEqual(metadata.audio_sample_rate, 48_000)
            self.assertEqual(metadata.audio_channels, 1)
            print(
                "FC007B3D_DEMO "
                + json.dumps(
                    {
                        "audio": "fake-test-tts",
                        "codec": metadata.codec,
                        "contact_sheet": contact.relative_to(repo).as_posix(),
                        "duration_ms": metadata.duration_ms,
                        "manifest": manifest_destination.relative_to(repo).as_posix(),
                        "path": destination.relative_to(repo).as_posix(),
                        "production_eligible": manifest["production_eligible"],
                        "sha256": sha256_file(destination),
                        "size": destination.stat().st_size,
                        "voice_is_fake": manifest["voice_is_fake"],
                    },
                    sort_keys=True,
                )
            )
