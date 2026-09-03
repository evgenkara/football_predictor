"""Opt-in local-only FC-007B.2 prototype or production demo generation."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from django.test import TestCase
from PIL import Image, ImageDraw, ImageFont

from content_engine.assets.service import register_team_crest
from content_engine.audio.profiles import PRODUCTION_CANDIDATE_VOICE_CONFIG
from content_engine.audio.models import VoiceConfig
from content_engine.audio.renderer import manifest_logical_path, render_audiovisual_video
from content_engine.audio.tts import ChatterboxTtsBackend, DeterministicFakeTtsBackend
from content_engine.generation import generate_weekend_radar_content
from content_engine.models import ContentItem
from content_engine.opportunities.weekend_radar import select_weekend_radar
from content_engine.rendering.ffmpeg import probe_video
from content_engine.rendering.renderer import render_vertical_video, sha256_file
from content_engine.rendering.scenes import build_timeline
from content_engine.rendering.validation import validate_content_item
from football.models import Match, Season, Team, Tournament
from predictions.services.snapshots import (
    MARKETS_SCHEMA_V1,
    create_prediction_snapshot,
    publish_prediction_snapshot,
)


def _synthetic_crest(path, initials, primary, secondary):
    image = Image.new("RGBA", (360, 420), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.polygon(
        ((34, 28), (326, 28), (326, 250), (180, 394), (34, 250)),
        fill=primary,
        outline=(246, 244, 226, 255),
        width=10,
    )
    draw.polygon(
        ((68, 62), (292, 62), (292, 232), (180, 350), (68, 232)),
        fill=secondary,
    )
    font = ImageFont.truetype(
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 92
    )
    box = draw.textbbox((0, 0), initials, font=font)
    draw.text(
        ((360 - box[2] + box[0]) / 2, 145), initials,
        font=font, fill=(255, 255, 255, 255),
    )
    image.save(path, format="PNG")


class Fc007b2DemoIntegrationTests(TestCase):
    def _snapshot(self, match, index):
        snapshot = create_prediction_snapshot(
            match=match,
            model_run_key=f"fc007b2-demo:{index}",
            model_name="fc007b2_demo",
            model_version="1.0",
            feature_version="demo.v1",
            generated_at=match.start_timestamp - timedelta(hours=4),
            data_cutoff_at=match.start_timestamp - timedelta(hours=5),
            created_at=match.start_timestamp - timedelta(hours=3),
            code_revision="fc007b2-demo",
            markets_schema_version=MARKETS_SCHEMA_V1,
            markets={
                "match_result": {
                    "home": 0.34 + index * 0.01,
                    "draw": 0.32,
                    "away": 0.34 - index * 0.01,
                },
                "both_teams_to_score": {
                    "yes": 0.68 - index * 0.02,
                    "no": 0.32 + index * 0.02,
                },
                "total_goals": {
                    "2.5": {
                        "over": 0.64 - index * 0.01,
                        "under": 0.36 + index * 0.01,
                    }
                },
            },
        )
        publish_prediction_snapshot(snapshot)
        return snapshot

    def _contact_sheet(self, video, timeline, destination, workspace):
        workspace.mkdir(parents=True, exist_ok=True)
        frames = []
        for index, scene in enumerate(timeline.scenes):
            frame = workspace / f"contact-{index}.png"
            timestamp_ms = scene.start_ms + scene.duration_ms // 2
            result = subprocess.run(
                [
                    "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin",
                    "-ss", f"{timestamp_ms / 1000:.3f}", "-i", str(video),
                    "-frames:v", "1", "-vf", "scale=270:480", str(frame),
                ],
                capture_output=True, text=True, check=False, shell=False, timeout=120,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            with Image.open(frame) as source:
                frames.append(source.convert("RGB"))
        sheet = Image.new("RGB", (1080, 960), (7, 31, 30))
        for index, frame in enumerate(frames):
            sheet.paste(frame, ((index % 4) * 270, (index // 4) * 480))
        sheet.save(destination, format="PNG")

    def test_generate_weekend_radar_demo(self):
        if os.environ.get("RUN_FC007B2_DEMO") != "1":
            self.skipTest("Set RUN_FC007B2_DEMO=1 for local demo rendering.")
        if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
            self.skipTest("Local ffmpeg and ffprobe are required.")

        repo = Path(__file__).resolve().parents[2]
        now = datetime(2026, 9, 3, 6, tzinfo=timezone.utc)
        tournament_names = ("Premier Demo", "Continental Cup", "National Series")
        tournaments = [
            Tournament.objects.create(name=name, country_code="GB")
            for name in tournament_names
        ]
        seasons = [
            Season.objects.create(tournament=value, name="2026/27")
            for value in tournaments
        ]
        names = (
            "North City", "South United", "Riverside FC", "Capital Athletic",
            "Harbor Town", "Forest Rovers", "Eastborough", "West Vale",
            "Metro Stars", "Lakeside Albion",
        )
        teams = [Team.objects.create(name=name) for name in names]
        kickoff_times = (
            datetime(2026, 9, 5, 17, 0, tzinfo=timezone.utc),
            datetime(2026, 9, 6, 15, 30, tzinfo=timezone.utc),
            datetime(2026, 9, 5, 12, 0, tzinfo=timezone.utc),
            datetime(2026, 9, 4, 18, 0, tzinfo=timezone.utc),
            datetime(2026, 9, 6, 18, 45, tzinfo=timezone.utc),
        )
        matches = []
        for index, kickoff in enumerate(kickoff_times):
            tournament_index = index % 3
            matches.append(
                Match.objects.create(
                    home_team=teams[index * 2],
                    away_team=teams[index * 2 + 1],
                    tournament=tournaments[tournament_index],
                    season=seasons[tournament_index],
                    start_timestamp=kickoff,
                    status="scheduled",
                )
            )

        with tempfile.TemporaryDirectory(prefix="fc007b2-demo-") as root_name:
            root = Path(root_name)
            asset_root = root / "assets"
            colors = (
                ((28, 105, 76, 255), (181, 229, 51, 255)),
                ((20, 82, 136, 255), (255, 124, 38, 255)),
                ((104, 44, 139, 255), (212, 219, 68, 255)),
                ((154, 55, 45, 255), (250, 181, 46, 255)),
                ((20, 120, 124, 255), (238, 230, 194, 255)),
                ((69, 80, 163, 255), (231, 91, 67, 255)),
                ((56, 111, 47, 255), (245, 236, 205, 255)),
                ((127, 48, 85, 255), (190, 239, 48, 255)),
                ((35, 93, 135, 255), (255, 119, 37, 255)),
                ((91, 72, 38, 255), (222, 241, 202, 255)),
            )
            for index, team in enumerate(teams):
                source = root / f"crest-{index}.png"
                initials = "".join(part[0] for part in team.name.split())[:2]
                _synthetic_crest(source, initials, *colors[index])
                register_team_crest(
                    team=team,
                    source_path=source,
                    source_name="fc007b2-synthetic-demo",
                    source_reference=f"procedurally generated {initials} shield",
                    usage_approved=True,
                    asset_root=asset_root,
                )
            for index, match in enumerate(matches[:3]):
                self._snapshot(match, index)

            selection = select_weekend_radar(
                now=now,
                asset_root=asset_root,
                competition_priorities={
                    tournaments[0].pk: 0.9,
                    tournaments[1].pk: 0.8,
                    tournaments[2].pk: 0.7,
                },
            )
            generated = generate_weekend_radar_content(
                selection,
                now=now,
                asset_root=asset_root,
                competition_priorities={
                    tournaments[0].pk: 0.9,
                    tournaments[1].pk: 0.8,
                    tournaments[2].pk: 0.7,
                },
            )
            item = generated.content_item
            silent = render_vertical_video(
                item,
                render_key="fc007b2-weekend-radar:silent",
                artifact_root=root,
                asset_root=asset_root,
                now=datetime(2026, 9, 3, 7, tzinfo=timezone.utc),
                timeout=600,
            )
            neural = os.environ.get("FC007B2_NEURAL_TTS") == "1"
            voice = (
                replace(
                    PRODUCTION_CANDIDATE_VOICE_CONFIG,
                    device=os.environ.get("FC007B2_TTS_DEVICE", "cuda"),
                )
                if neural
                else VoiceConfig("fake-test-tts", "synthetic", 165, 185)
            )
            backend = (
                ChatterboxTtsBackend(voice, timeout=3600)
                if neural
                else DeterministicFakeTtsBackend(milliseconds_per_word=90)
            )
            render_time = datetime(2026, 9, 3, 8, tzinfo=timezone.utc)
            render_key = (
                "fc007b2-weekend-radar:production"
                if neural
                else "fc007b2-weekend-radar:prototype"
            )
            final = render_audiovisual_video(
                item,
                source_render=silent,
                render_key=render_key,
                artifact_root=root,
                tts_backend=backend,
                voice_config=voice,
                now=render_time,
                timeout=600,
                stock_music_manifest=(
                    repo / "artifacts/content/music/approved/manifest.json"
                    if neural else None
                ),
                music_asset_root=repo if neural else None,
                allow_prototype_music=not neural,
            )
            demo_root = repo / "artifacts/content/demo"
            demo_root.mkdir(parents=True, exist_ok=True)
            artifact_stem = (
                "fc007b2-weekend-radar-demo"
                if neural else "fc007b2-weekend-radar-prototype"
            )
            destination = demo_root / f"{artifact_stem}.mp4"
            shutil.copy2(root / final.artifact_path, destination)
            source_manifest = root / manifest_logical_path(
                item, render_key, render_time
            )
            manifest_destination = demo_root / f"{artifact_stem}-manifest.json"
            shutil.copy2(source_manifest, manifest_destination)
            manifest = json.loads(manifest_destination.read_text(encoding="utf-8"))
            self.assertIs(manifest["voice_is_fake"], not neural)
            self.assertIs(manifest["production_eligible"], neural)

            content = validate_content_item(
                item, allowed_statuses=(ContentItem.Status.RENDERED,)
            )
            timeline = build_timeline(content)
            contact = demo_root / (
                "fc007b2-weekend-radar-production-contact-sheet.png"
                if neural else "fc007b2-weekend-radar-contact-sheet.png"
            )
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
                "FC007B2_DEMO "
                + json.dumps(
                    {
                        "audio": "chatterbox" if neural else "fake-test-tts",
                        "codec": metadata.codec,
                        "duration_ms": metadata.duration_ms,
                        "path": destination.relative_to(repo).as_posix(),
                        "contact_sheet": contact.relative_to(repo).as_posix(),
                        "manifest": manifest_destination.relative_to(repo).as_posix(),
                        "production_eligible": manifest["production_eligible"],
                        "sha256": sha256_file(destination),
                        "size": destination.stat().st_size,
                        "voice_is_fake": manifest["voice_is_fake"],
                        "cuda": backend.last_worker_metadata if neural else None,
                    },
                    sort_keys=True,
                )
            )
