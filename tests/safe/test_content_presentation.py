from array import array
import hashlib
import inspect
import math
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch
import wave

from django.test import SimpleTestCase
from PIL import Image

from content_engine.audio.models import NarrationCue, NarrationPlan, VoiceConfig
from content_engine.audio.music import (
    MIX_POLICY,
    MixResult,
    MusicBed,
    SAMPLE_RATE,
    analyze_wav,
    generate_music_bed,
    get_prototype_music_config,
    mix_voice_and_music,
    music_gain_at_ms,
)
from content_engine.audio.renderer import _manifest, render_audiovisual_video
from content_engine.audio.stock import (
    STOCK_MANIFEST_VERSION,
    StockMusicAsset,
    StockMusicError,
    load_stock_music_registry,
    prepare_stock_music_bed,
    resolve_stock_music_asset,
)
from content_engine.audio.tts import DeterministicFakeTtsBackend
from content_engine.presentation import (
    PRESENTATION_PROFILES,
    contrast_ratio,
    get_presentation_profile,
    registered_presentation_profiles,
)
from content_engine.rendering.frames import render_scene_frame
from content_engine.rendering.models import Scene, SceneType
from content_engine.rendering.motion import motion_state


def _silence(path, duration_ms):
    frames = round(duration_ms * SAMPLE_RATE / 1000)
    pcm = array("h", [0]) * frames
    if sys.byteorder != "little":
        pcm.byteswap()
    with wave.open(str(path), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(SAMPLE_RATE)
        output.writeframes(pcm.tobytes())
    return path


def _segment_rms(path, start_ms, end_ms):
    with wave.open(str(path), "rb") as source:
        source.setpos(round(start_ms * SAMPLE_RATE / 1000))
        pcm = array("h")
        pcm.frombytes(source.readframes(round((end_ms - start_ms) * SAMPLE_RATE / 1000)))
    if sys.byteorder != "little":
        pcm.byteswap()
    return math.sqrt(sum((sample / 32768) ** 2 for sample in pcm) / len(pcm))


class PresentationRegistryTests(SimpleTestCase):
    def test_six_immutable_profiles_have_unique_identifiers_and_palettes(self):
        profiles = registered_presentation_profiles()
        self.assertEqual(len(profiles), 6)
        self.assertEqual(len(PRESENTATION_PROFILES), 6)
        self.assertEqual(len({profile.content_type for profile in profiles}), 6)
        self.assertEqual(len({profile.visual.palette_signature for profile in profiles}), 6)
        self.assertEqual(len({profile.visual.background_style for profile in profiles}), 6)
        self.assertEqual(len({profile.motion.key for profile in profiles}), 6)
        self.assertEqual(len({profile.music.key for profile in profiles}), 6)
        self.assertEqual(len({profile.music.asset_key for profile in profiles}), 6)
        with self.assertRaises(TypeError):
            PRESENTATION_PROFILES["new"] = profiles[0]

    def test_palette_values_and_core_contrast_are_valid(self):
        for profile in registered_presentation_profiles():
            for color in profile.visual.palette_signature:
                self.assertEqual(len(color), 3)
                self.assertTrue(all(isinstance(channel, int) and 0 <= channel <= 255 for channel in color))
            self.assertGreaterEqual(contrast_ratio(profile.visual.text_primary, profile.visual.surface), 4.5)
            self.assertGreaterEqual(contrast_ratio(profile.visual.text_secondary, profile.visual.surface), 3.0)

    def test_expected_product_identity_markers(self):
        prediction = get_presentation_profile("prediction_of_day")
        stats = get_presentation_profile("stat_battle")
        review = get_presentation_profile("post_match_recap")
        round_recap = get_presentation_profile("round_in_60")
        self.assertEqual(prediction.visual.key, "neon_analytics")
        self.assertEqual(prediction.visual.background_style, "neon_data_pitch")
        self.assertTrue(stats.visual.high_key)
        self.assertGreater(sum(stats.visual.background), 650)
        self.assertNotEqual(review.visual.positive, review.visual.negative)
        self.assertEqual(review.visual.background_style, "graphite_scoreboard")
        self.assertEqual(round_recap.visual.key, "round_recap")
        self.assertEqual(round_recap.motion.key, "scoreboard_roll")
        self.assertEqual(round_recap.music.asset_key, "round-in-60-stock-v1")

    def test_background_families_render_distinct_deterministic_frames(self):
        scene = Scene("brand", 0, 1500, SceneType.BRAND_INTRO, "MAGICSCORE", "Show identity")
        hashes = []
        with tempfile.TemporaryDirectory() as directory:
            for profile in registered_presentation_profiles():
                state = motion_state(scene, 900, motion_profile=profile.motion)
                output = Path(directory) / f"{profile.content_type}.png"
                render_scene_frame(scene, output, state=state, presentation_profile=profile)
                with Image.open(output) as image:
                    self.assertEqual(image.size, (1080, 1920))
                hashes.append(hashlib.sha256(output.read_bytes()).hexdigest())
        self.assertEqual(len(set(hashes)), 6)


class ProceduralMusicTests(SimpleTestCase):
    def test_music_is_deterministic_valid_non_silent_and_distinct(self):
        hashes = []
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for profile in registered_presentation_profiles():
                config = get_prototype_music_config(profile.music)
                first = generate_music_bed(config, 1800, root / f"{profile.content_type}-1.wav")
                second = generate_music_bed(config, 1800, root / f"{profile.content_type}-2.wav")
                self.assertEqual(first.sha256, second.sha256)
                self.assertEqual(first.sample_rate, SAMPLE_RATE)
                self.assertEqual(first.duration_ms, 1800)
                self.assertGreater(first.rms, 0.005)
                self.assertLess(first.peak, 1.0)
                hashes.append(first.sha256)
            self.assertEqual(len(set(hashes)), 6)

    def test_smooth_cue_ducking_is_measurable_and_duration_exact(self):
        profile = get_presentation_profile("prediction_of_day")
        cue = NarrationCue("voice", "scene", "Voice", 1000, 2500, 1500, "Voice", 1500)
        gains = [music_gain_at_ms(index, (cue,), profile.music) for index in range(700, 3101)]
        self.assertEqual(min(gains), profile.music.duck_gain)
        self.assertEqual(gains[0], 1.0)
        self.assertEqual(gains[-1], 1.0)
        self.assertLess(max(abs(a - b) for a, b in zip(gains, gains[1:])), 0.02)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            bed = generate_music_bed(get_prototype_music_config(profile.music), 4000, root / "music.wav")
            voice = _silence(root / "voice.wav", 4000)
            ducked = mix_voice_and_music(voice, bed, (cue,), root / "ducked.wav", theme=profile.music)
            open_mix = mix_voice_and_music(voice, bed, (), root / "open.wav", theme=profile.music)
            self.assertEqual(ducked.policy, MIX_POLICY)
            self.assertEqual(ducked.clipped_samples, 0)
            self.assertLess(ducked.peak, 1.0)
            self.assertEqual(analyze_wav(ducked.path)[0], 4 * SAMPLE_RATE)
            self.assertLess(_segment_rms(ducked.path, 1300, 2200), _segment_rms(open_mix.path, 1300, 2200) * 0.45)
            self.assertGreater(_segment_rms(ducked.path, 3200, 3800), _segment_rms(ducked.path, 1300, 2200))


class StockMusicBoundaryTests(SimpleTestCase):
    def test_production_renderer_has_no_procedural_fallback(self):
        parameter = inspect.signature(render_audiovisual_video).parameters["allow_prototype_music"]
        self.assertIs(parameter.default, False)

    def _asset(self, path, *, sha256, approved=True):
        return StockMusicAsset(
            internal_key="prediction-stock-v1",
            title="Human-selected local candidate",
            author="Documented Creator",
            source_provider="pixabay",
            source_page_url="https://pixabay.com/music/example-track/",
            license_name="Pixabay Content License",
            license_url="https://pixabay.com/service/license-summary/",
            acquisition_date="2026-09-02",
            local_relative_path=path,
            sha256=sha256,
            duration_ms=5000,
            sample_rate=48000,
            usage_approved=approved,
            intended_formats=("prediction_of_day",),
            content_id_registered=True,
        )

    def test_missing_or_unapproved_registry_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(StockMusicError, "missing"):
                load_stock_music_registry(Path(directory) / "missing.json")
            asset = self._asset("artifacts/content/music/stock/track.wav", sha256="0" * 64, approved=False)
            from content_engine.audio.stock import StockMusicRegistry
            with self.assertRaisesRegex(StockMusicError, "not usage-approved"):
                StockMusicRegistry((asset,)).get_approved(
                    get_presentation_profile("prediction_of_day").music,
                    content_type="prediction_of_day",
                )

    def test_manifest_loads_and_asset_resolution_pins_sha(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            relative = "artifacts/content/music/stock/track.wav"
            source = root / relative
            source.parent.mkdir(parents=True)
            source.write_bytes(b"approved-local-stock-fixture")
            sha = hashlib.sha256(source.read_bytes()).hexdigest()
            asset = self._asset(relative, sha256=sha)
            manifest = root / "manifest.json"
            manifest.write_text(
                __import__("json").dumps({
                    "version": STOCK_MANIFEST_VERSION,
                    "assets": [{
                        "internal_key": asset.internal_key, "title": asset.title,
                        "author": asset.author, "source_provider": asset.source_provider,
                        "source_page_url": asset.source_page_url,
                        "license_name": asset.license_name, "license_url": asset.license_url,
                        "acquisition_date": asset.acquisition_date,
                        "local_relative_path": asset.local_relative_path,
                        "sha256": asset.sha256, "duration_ms": asset.duration_ms,
                        "sample_rate": asset.sample_rate, "usage_approved": True,
                        "content_id_registered": True,
                        "intended_formats": list(asset.intended_formats),
                    }],
                }),
                encoding="utf-8",
            )
            registry = load_stock_music_registry(manifest)
            selected = registry.get_approved(
                get_presentation_profile("prediction_of_day").music,
                content_type="prediction_of_day",
            )
            self.assertEqual(resolve_stock_music_asset(selected, asset_root=root), source)
            source.write_bytes(b"tampered")
            with self.assertRaisesRegex(StockMusicError, "SHA-256"):
                resolve_stock_music_asset(selected, asset_root=root)

    def test_stock_preparation_is_local_exact_and_keeps_source_provenance(self):
        profile = get_presentation_profile("prediction_of_day")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            relative = "artifacts/content/music/stock/track.wav"
            source = root / relative
            config = get_prototype_music_config(profile.music)
            fixture = generate_music_bed(config, 5000, source)
            asset = self._asset(relative, sha256=fixture.sha256)
            output = root / "prepared.wav"

            def complete(args, **kwargs):
                if args[0] == "ffprobe":
                    return SimpleNamespace(
                        returncode=0,
                        stdout='{"streams":[{"codec_type":"audio","sample_rate":"48000"}],"format":{"duration":"5.000"}}',
                        stderr="",
                    )
                generate_music_bed(config, 2000, Path(args[-1]))
                return SimpleNamespace(returncode=0, stdout="", stderr="")

            with patch("content_engine.audio.stock.subprocess.run", side_effect=complete) as run:
                bed = prepare_stock_music_bed(
                    asset, profile.music, asset_root=root, duration_ms=2000, output_path=output
                )
            command = run.call_args_list[-1].args[0]
            self.assertIn("-stream_loop", command)
            self.assertIn("atrim=duration=2.000", command[command.index("-af") + 1])
            self.assertEqual(bed.source_type, "approved_stock")
            self.assertEqual(bed.source_asset.sha256, asset.sha256)
            self.assertEqual(bed.duration_ms, 2000)

    def test_stock_preparation_retries_full_scale_source_with_fixed_headroom(self):
        profile = get_presentation_profile("prediction_of_day")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            relative = "artifacts/content/music/stock/track.wav"
            source = root / relative
            source.parent.mkdir(parents=True)
            source.write_bytes(b"approved-local-stock-fixture")
            asset = self._asset(relative, sha256=hashlib.sha256(source.read_bytes()).hexdigest())
            output = root / "prepared.wav"

            def complete(args, **kwargs):
                if args[0] == "ffprobe":
                    return SimpleNamespace(
                        returncode=0,
                        stdout='{"streams":[{"codec_type":"audio","sample_rate":"48000"}],'
                        '"format":{"duration":"5.000"}}',
                        stderr="",
                    )
                Path(args[-1]).write_bytes(b"prepared")
                return SimpleNamespace(returncode=0, stdout="", stderr="")

            with (
                patch("content_engine.audio.stock.subprocess.run", side_effect=complete) as run,
                patch(
                    "content_engine.audio.stock.analyze_wav",
                    side_effect=((96000, 1.0, 0.2), (96000, 0.95, 0.19)),
                ),
            ):
                bed = prepare_stock_music_bed(
                    asset, profile.music, asset_root=root, duration_ms=2000,
                    output_path=output,
                )

            ffmpeg_commands = [call.args[0] for call in run.call_args_list if call.args[0][0] == "ffmpeg"]
            self.assertEqual(len(ffmpeg_commands), 2)
            self.assertNotIn("volume=0.950000", ffmpeg_commands[0][ffmpeg_commands[0].index("-af") + 1])
            self.assertIn("volume=0.950000", ffmpeg_commands[1][ffmpeg_commands[1].index("-af") + 1])
            self.assertEqual(bed.peak, 0.95)
            self.assertEqual(bed.duration_ms, 2000)

    def test_render_manifest_pins_license_and_marks_fake_voice_nonproduction(self):
        profile = get_presentation_profile("prediction_of_day")
        asset = self._asset("artifacts/content/music/stock/track.wav", sha256="a" * 64)
        bed = MusicBed(
            Path("prepared.wav"), profile.music.key, "approved-stock-asset",
            "ffmpeg-stock-preparer.v1", None, None, "approved_stock", "b" * 64,
            4000, SAMPLE_RATE, 0.5, 0.1, asset,
        )
        mix = MixResult(Path("mix.wav"), MIX_POLICY, 0.92, 0.2, 0.3, 160, 520, 0.6, 0.1, 0)
        cue = NarrationCue("cue", "scene", "Voice", 500, 1000, 500, "Voice", 500)
        backend = DeterministicFakeTtsBackend(fixed_duration_ms=500)
        data = _manifest(
            content_item=SimpleNamespace(pk=1, content_key="content"),
            source_render=SimpleNamespace(
                pk=2, render_key="source", artifact_sha256="c" * 64,
                renderer_name="magicscore_vertical", renderer_version="fc007a1.visual.v1",
            ),
            final_render=SimpleNamespace(render_key="final"),
            plan=NarrationPlan("en", 4000, (cue,)),
            voice_config=VoiceConfig(backend.name, "test", 165, 185),
            backend=backend,
            used_rates=(165,), tempo_adjustments=(1.0,),
            audio_sha256="d" * 64, caption_sha256="e" * 64, final_sha256="f" * 64,
            presentation_profile=profile, music_bed=bed, mix_result=mix,
        )
        self.assertEqual(data["music_asset"]["sha256"], asset.sha256)
        self.assertEqual(data["music_asset"]["license_url"], asset.license_url)
        self.assertEqual(data["music_asset"]["source_page_url"], asset.source_page_url)
        self.assertTrue(data["music_asset"]["content_id_registered"])
        self.assertTrue(data["voice_is_fake"])
        self.assertFalse(data["production_eligible"])
