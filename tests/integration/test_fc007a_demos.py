"""Opt-in, local-only FC-007A audiovisual demo generation."""

from datetime import datetime, timedelta, timezone
from dataclasses import replace
import json
import os
from pathlib import Path
import shutil
import tempfile
import time

from django.test import TestCase
from PIL import Image, ImageDraw, ImageFont

from content_engine.assets.service import register_team_crest
from content_engine.audio.profiles import PRODUCTION_CANDIDATE_VOICE_CONFIG
from content_engine.audio.renderer import render_audiovisual_video
from content_engine.audio.models import VoiceConfig
from content_engine.audio.tts import ChatterboxTtsBackend, DeterministicFakeTtsBackend
from content_engine.generation import generate_content_from_opportunity
from content_engine.opportunities.models import OpportunityContentType
from content_engine.opportunities.selector import select_content_opportunities
from content_engine.rendering.ffmpeg import probe_video
from content_engine.rendering.renderer import render_vertical_video, sha256_file
from football.models import Match, Season, Team, Tournament
from predictions.services.snapshots import (
    MARKETS_SCHEMA_V1,
    create_prediction_snapshot,
    publish_prediction_snapshot,
)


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


class Fc007aDemoIntegrationTests(TestCase):
    def create_snapshot(self, match, *, suffix, markets):
        snapshot = create_prediction_snapshot(
            match=match,
            model_run_key=f"fc007a-demo:{suffix}",
            model_name="fc007a_demo",
            model_version="1.0",
            feature_version="demo.v1",
            generated_at=match.start_timestamp - timedelta(hours=2),
            data_cutoff_at=match.start_timestamp - timedelta(hours=3),
            code_revision="fc007a-demo",
            markets_schema_version=MARKETS_SCHEMA_V1,
            markets=markets,
        )
        publish_prediction_snapshot(snapshot)
        return snapshot

    def test_generate_three_single_match_demos(self):
        if os.environ.get("RUN_FC007A_DEMOS") != "1":
            self.skipTest("Set RUN_FC007A_DEMOS=1 for local demo rendering.")
        if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
            self.skipTest("Local ffmpeg and ffprobe are required.")

        repo = Path(__file__).resolve().parents[2]
        kickoff = datetime(2026, 9, 3, 18, 0, tzinfo=timezone.utc)
        home = Team.objects.create(name="North City")
        away = Team.objects.create(name="South United")
        opponents = [Team.objects.create(name=f"Demo History {index}") for index in range(10)]
        tournament = Tournament.objects.create(name="Demo League", country_code="GB")
        season = Season.objects.create(tournament=tournament, name="2026/27")
        preview_match = Match.objects.create(
            home_team=home,
            away_team=away,
            tournament=tournament,
            season=season,
            start_timestamp=kickoff,
            status="scheduled",
        )
        preview_snapshot = self.create_snapshot(
            preview_match,
            suffix="preview",
            markets={"both_teams_to_score": {"yes": 0.68, "no": 0.32}},
        )

        scorelines = ((2, 0), (1, 1), (0, 1), (3, 1), (1, 0))
        for team, offset in ((home, 0), (away, 5)):
            for index, (goals_for, goals_against) in enumerate(scorelines):
                home_side = index % 2 == 0
                Match.objects.create(
                    home_team=team if home_side else opponents[offset + index],
                    away_team=opponents[offset + index] if home_side else team,
                    tournament=tournament,
                    season=season,
                    start_timestamp=kickoff - timedelta(days=index + 1),
                    status="finished",
                    home_score=goals_for if home_side else goals_against,
                    away_score=goals_against if home_side else goals_for,
                )
        stat_match = Match.objects.create(
            home_team=home,
            away_team=away,
            tournament=tournament,
            season=season,
            start_timestamp=kickoff + timedelta(days=1),
            status="scheduled",
        )
        review_match = Match.objects.create(
            home_team=home,
            away_team=away,
            tournament=tournament,
            season=season,
            start_timestamp=kickoff - timedelta(days=1),
            status="finished",
            home_score=2,
            away_score=1,
        )
        review_snapshot = self.create_snapshot(
            review_match,
            suffix="review",
            markets={
                "match_result": {"home": 0.52, "draw": 0.25, "away": 0.23},
                "both_teams_to_score": {"yes": 0.68, "no": 0.32},
                "total_goals": {"3.5": {"over": 0.61, "under": 0.39}},
            },
        )
        self.assertIsNotNone(preview_snapshot.pk)
        self.assertIsNotNone(review_snapshot.pk)

        preview_now = kickoff - timedelta(hours=12)
        stat_now = kickoff - timedelta(hours=12)
        review_now = kickoff + timedelta(hours=2)
        preview_opportunity = select_content_opportunities(
            start_at=kickoff - timedelta(hours=1),
            end_at=kickoff + timedelta(hours=1),
            now=preview_now,
            match_queryset=Match.objects.filter(pk=preview_match.pk),
            content_types=(OpportunityContentType.MATCH_PREVIEW,),
        )[0]
        stat_opportunity = select_content_opportunities(
            start_at=stat_match.start_timestamp - timedelta(hours=1),
            end_at=stat_match.start_timestamp + timedelta(hours=1),
            now=stat_now,
            match_queryset=Match.objects.filter(pk=stat_match.pk),
            content_types=(OpportunityContentType.STAT_BATTLE,),
        )[0]
        review_opportunity = select_content_opportunities(
            start_at=review_match.start_timestamp - timedelta(hours=1),
            end_at=review_match.start_timestamp + timedelta(hours=1),
            now=review_now,
            match_queryset=Match.objects.filter(pk=review_match.pk),
            content_types=(OpportunityContentType.POST_MATCH_REVIEW,),
        )[0]
        items = (
            ("match-preview", generate_content_from_opportunity(preview_opportunity, now=preview_now).content_item),
            ("stat-battle", generate_content_from_opportunity(stat_opportunity, now=stat_now).content_item),
            ("post-match-review", generate_content_from_opportunity(review_opportunity, now=review_now).content_item),
        )
        requested = {
            value.strip()
            for value in os.environ.get(
                "FC007A_FORMATS",
                "match-preview,stat-battle,post-match-review",
            ).split(",")
            if value.strip()
        }
        supported = {slug for slug, _item in items}
        if not requested or requested - supported:
            self.fail("FC007A_FORMATS must contain supported comma-separated slugs.")
        items = tuple(entry for entry in items if entry[0] in requested)

        neural = os.environ.get("FC007A_NEURAL_TTS") == "1"
        requested_device = os.environ.get("FC007A_TTS_DEVICE", "cpu")
        voice_config = (
            replace(PRODUCTION_CANDIDATE_VOICE_CONFIG, device=requested_device)
            if neural
            else VoiceConfig("fake-test-tts", "synthetic", 165, 185)
        )
        backend = (
            ChatterboxTtsBackend(voice_config, timeout=3600)
            if neural
            else DeterministicFakeTtsBackend(milliseconds_per_word=105)
        )
        with tempfile.TemporaryDirectory(prefix="fc007a-demo-") as root_name:
            root = Path(root_name)
            asset_root = root / "assets"
            home_source = root / "north-city.png"
            away_source = root / "south-united.png"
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
            register_team_crest(
                team=home,
                source_path=home_source,
                source_name="fc007a-synthetic-demo",
                source_reference="procedurally generated NC shield",
                usage_approved=True,
                asset_root=asset_root,
            )
            register_team_crest(
                team=away,
                source_path=away_source,
                source_name="fc007a-synthetic-demo",
                source_reference="procedurally generated SU shield",
                usage_approved=True,
                asset_root=asset_root,
            )
            demo_root = repo / "artifacts/content/demo"
            demo_root.mkdir(parents=True, exist_ok=True)
            results = []
            for index, (slug, item) in enumerate(items, start=1):
                silent = render_vertical_video(
                    item,
                    render_key=f"fc007a-demo:{slug}:silent",
                    artifact_root=root,
                    asset_root=asset_root,
                    now=datetime(2026, 9, 2, tzinfo=timezone.utc),
                    timeout=300,
                )
                neural_started = time.monotonic()
                final = render_audiovisual_video(
                    item,
                    source_render=silent,
                    render_key=f"fc007a-demo:{slug}:final",
                    artifact_root=root,
                    tts_backend=backend,
                    voice_config=voice_config,
                    now=datetime(2026, 9, 2, index, tzinfo=timezone.utc),
                    timeout=900,
                )
                neural_elapsed_seconds = time.monotonic() - neural_started
                source = root / final.artifact_path
                destination = demo_root / f"fc007a-{slug}-demo.mp4"
                shutil.copy2(source, destination)
                metadata = probe_video(destination)
                self.assertEqual((metadata.width, metadata.height), (1080, 1920))
                self.assertEqual((metadata.codec, metadata.pixel_format), ("h264", "yuv420p"))
                self.assertAlmostEqual(metadata.fps, 30.0, places=2)
                self.assertEqual(metadata.audio_stream_count, 1)
                self.assertEqual(metadata.audio_codec, "aac")
                self.assertEqual(metadata.audio_sample_rate, 48_000)
                self.assertEqual(metadata.audio_channels, 1)
                result = {
                        "audio": "chatterbox" if neural else "fake-test-tts",
                        "duration_ms": metadata.duration_ms,
                        "path": destination.relative_to(repo).as_posix(),
                        "sha256": sha256_file(destination),
                        "size": destination.stat().st_size,
                }
                if neural:
                    result.update(
                        {
                            "cuda_device_name": backend.last_worker_metadata.get(
                                "cuda_device_name"
                            ),
                            "cuda_peak_allocated_bytes": backend.last_worker_metadata.get(
                                "cuda_peak_allocated_bytes"
                            ),
                            "cuda_peak_reserved_bytes": backend.last_worker_metadata.get(
                                "cuda_peak_reserved_bytes"
                            ),
                            "device": backend.last_worker_metadata.get("device"),
                            "model_device": backend.last_worker_metadata.get("model_device"),
                            "neural_elapsed_seconds": round(neural_elapsed_seconds, 3),
                            "torch_version": backend.last_worker_metadata.get("torch_version"),
                        }
                    )
                results.append(result)
            print("FC007A_DEMOS " + json.dumps(results, sort_keys=True))
