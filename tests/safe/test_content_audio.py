import ast
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
from unittest.mock import patch
import wave

from django.test import SimpleTestCase, TestCase

from content_engine.audio.captions import (
    CAPTION_MARGIN_V,
    CAPTION_MAX_WIDTH_PX,
    CaptionError,
    ass_timestamp,
    render_ass,
    wrap_caption,
)
from content_engine.audio.ffmpeg import (
    AudioMediaError,
    assemble_audio_timeline,
    mux_burned_captions,
)
from content_engine.audio.models import NarrationCue, NarrationPlan, VoiceConfig
from content_engine.audio.narration import (
    NarrationDoesNotFit,
    NarrationError,
    UnsupportedNarrationLanguage,
    build_narration_plan,
    kickoff_speech,
    normalize_speech_text,
    percentage_speech,
    pronunciation_text,
)
from content_engine.audio.renderer import (
    RENDERER_VERSION,
    AudioRenderError,
    _json_bytes,
    _manifest,
    manifest_logical_path,
    render_audiovisual_video,
)
from content_engine.audio.tts import (
    DeterministicFakeTtsBackend,
    TtsError,
    synthesize_plan,
    wav_duration_ms,
)
from content_engine.audio.validation import (
    AudioRenderValidationError,
    resolve_source_render,
    validate_final_video,
)
from content_engine.models import ContentItem, ContentRender, PublicationJob
from content_engine.rendering.ffmpeg import VideoMetadata
from content_engine.rendering.presentation import RenderPresentationContext
from content_engine.rendering.scenes import build_timeline
from content_engine.rendering.validation import validate_content_item
from tests.safe.test_content_rendering import content_payload


def audio_payload(*, prediction=True):
    payload = content_payload(prediction=prediction)
    sections = payload["narrative"]["sections"]
    if prediction:
        sections.extend(
            [
                {
                    "kind": "primary_signal",
                    "text": "The model probability for Both teams to score — Yes is 68%.",
                    "facts": [],
                },
                {
                    "kind": "supporting_signals",
                    "text": "Other published signals are North City win at 61% and Over 2.5 goals at 57%.",
                    "facts": [],
                },
            ]
        )
    sections.append(
        {
            "kind": "cta",
            "text": payload["cta"]["text"],
            "facts": [],
        }
    )
    return payload


def make_wav(path, duration_ms, *, rate=48_000):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as target:
        target.setnchannels(1)
        target.setsampwidth(2)
        target.setframerate(rate)
        target.writeframes(b"\0\0" * round(duration_ms * rate / 1000))
    return path


def measured_plan():
    return NarrationPlan(
        "en",
        4000,
        (
            NarrationCue("one", "scene-one", "First phrase.", 200, 800, 800, "First phrase.", audio_duration_ms=600),
            NarrationCue("two", "scene-two", "Second phrase.", 1800, 2400, 800, "Second phrase.", audio_duration_ms=600),
        ),
    )


class SpeechFormattingTests(SimpleTestCase):
    def test_percentage_is_human_readable_and_deterministic(self):
        self.assertEqual(percentage_speech(0.68), "68 percent")
        self.assertEqual(percentage_speech(0.625), "63 percent")

    def test_human_date_and_time_use_explicit_utc(self):
        self.assertEqual(
            kickoff_speech("2026-09-03T18:00:00Z"),
            "September 3rd at 6 PM UTC",
        )

    def test_explicit_presentation_timezone_is_used(self):
        self.assertEqual(
            kickoff_speech(
                "2026-09-03T18:00:00Z", timezone_name="Europe/Kyiv"
            ),
            "September 3rd at 9 PM Kyiv",
        )

    def test_raw_iso_timestamp_is_rejected(self):
        with self.assertRaisesRegex(NarrationError, "ISO"):
            normalize_speech_text("Kickoff 2026-09-03T18:00:00Z")

    def test_percent_and_punctuation_normalization(self):
        self.assertEqual(
            normalize_speech_text("Over 2.5 — 68%"),
            "Over 2.5, 68 percent",
        )

    def test_generic_acronym_pronunciation_does_not_change_semantic_text(self):
        semantic = normalize_speech_text("Kickoff 6 PM UTC.")
        self.assertEqual(semantic, "Kickoff 6 PM UTC.")
        self.assertEqual(pronunciation_text(semantic), "Kickoff 6 P M U T C.")

    def test_stored_context_date_and_24_hour_time_become_natural_speech(self):
        self.assertEqual(
            normalize_speech_text(
                "The match is scheduled on September 3 at 18:00 UTC."
            ),
            "The match is scheduled on September 3rd at 6 PM UTC.",
        )

    def test_forbidden_certainty_and_betting_language_is_rejected(self):
        for phrase in ("A guaranteed result", "This is a sure bet", "Bet now"):
            with self.subTest(phrase=phrase), self.assertRaises(NarrationError):
                normalize_speech_text(phrase)

    def test_voice_configuration_has_explicit_safe_rate_bounds(self):
        config = VoiceConfig("espeak-ng", "en-us", 165, 185)
        self.assertEqual((config.speaking_rate, config.maximum_speaking_rate), (165, 185))
        with self.assertRaises(ValueError):
            VoiceConfig("espeak-ng", "en-us", 165, 250)


class NarrationPlanTests(TestCase):
    def create_item(self, *, prediction=True, language="en"):
        return ContentItem.objects.create(
            content_key=f"audio-plan:{prediction}:{language}:{ContentItem.objects.count()}",
            content_type=(
                ContentItem.ContentType.PREDICTION_OF_DAY
                if prediction else ContentItem.ContentType.MATCH_PREVIEW
            ),
            status=ContentItem.Status.RENDERED,
            language=language,
            title="North City vs South United",
            hook="A stored synthetic hook.",
            script_text="A deterministic stored script with no additional inferred facts.",
            structured_payload=audio_payload(prediction=prediction),
            payload_version="content.v1",
        )

    def plan(self, item):
        content = validate_content_item(
            item,
            allowed_statuses=(ContentItem.Status.RENDERED,),
            presentation_context=RenderPresentationContext("UTC"),
        )
        timeline = build_timeline(content)
        return build_narration_plan(item, content, timeline), timeline

    def test_prediction_of_day_has_scene_order_and_no_brand_narration(self):
        plan, _ = self.plan(self.create_item())
        self.assertEqual(
            [cue.key for cue in plan.cues],
            ["match", "primary", "supporting-1", "supporting-2", "cta"],
        )
        self.assertNotIn("brand-intro", [cue.scene_key for cue in plan.cues])

    def test_preview_works_without_prediction_cues(self):
        plan, _ = self.plan(self.create_item(prediction=False))
        self.assertEqual([cue.key for cue in plan.cues], ["match", "context", "cta"])

    def test_optional_missing_supporting_signal_has_no_empty_cue(self):
        item = self.create_item()
        item.structured_payload["prediction"]["signals"] = item.structured_payload["prediction"]["signals"][:1]
        item.save()
        plan, _ = self.plan(item)
        self.assertEqual([cue.key for cue in plan.cues], ["match", "primary", "cta"])
        self.assertTrue(all(cue.text for cue in plan.cues))

    def test_cta_uses_deterministic_presentation_compaction(self):
        item = self.create_item()
        plan, _ = self.plan(item)
        self.assertEqual(plan.cues[-1].text, "Full match analysis in Magicscore.")
        self.assertIn("full match analysis", item.structured_payload["cta"]["text"].lower())

    def test_probability_facts_are_not_changed(self):
        plan, _ = self.plan(self.create_item())
        self.assertIn("68 percent", plan.cues[1].text)
        self.assertIn("61 percent", plan.cues[2].text)
        self.assertIn("57 percent", plan.cues[3].text)

    def test_proven_overlong_match_cue_compacts_speech_but_not_caption_facts(self):
        plan, _ = self.plan(self.create_item())
        self.assertEqual(plan.cues[0].text, "North City, South United. 6 P M.")
        self.assertEqual(
            plan.cues[0].caption_text,
            "North City against South United, 6 PM UTC.",
        )

    def test_primary_uses_compact_analyst_template(self):
        plan, _ = self.plan(self.create_item())
        self.assertEqual(
            plan.cues[1].caption_text,
            "Both teams to score: Yes, 68 percent.",
        )

    def test_proven_overlong_total_goals_cue_compacts_only_spoken_form(self):
        plan, _ = self.plan(self.create_item())
        self.assertEqual(plan.cues[3].text, "Over 2.5: 57 percent.")
        self.assertEqual(
            plan.cues[3].caption_text,
            "Over 2.5 goals: 57 percent.",
        )

    def test_same_input_produces_identical_immutable_plan(self):
        item = self.create_item()
        first, _ = self.plan(item)
        second, _ = self.plan(item)
        self.assertEqual(first, second)

    def test_cues_are_monotonic_inside_scenes_with_silent_gaps(self):
        plan, timeline = self.plan(self.create_item())
        scene_by_key = {scene.key: scene for scene in timeline.scenes}
        previous_end = 0
        gaps = []
        for cue in plan.cues:
            scene = scene_by_key[cue.scene_key]
            self.assertLess(cue.start_ms, cue.end_ms)
            self.assertGreaterEqual(cue.start_ms, scene.start_ms)
            self.assertLessEqual(cue.end_ms, scene.end_ms)
            gaps.append(cue.start_ms - previous_end)
            self.assertGreaterEqual(cue.start_ms, previous_end)
            previous_end = cue.end_ms
        self.assertLessEqual(previous_end, plan.timeline_duration_ms)
        self.assertTrue(any(gap >= 200 for gap in gaps))

    def test_unsupported_language_is_controlled(self):
        item = self.create_item(language="uk")
        content = validate_content_item(
            item, allowed_statuses=(ContentItem.Status.RENDERED,)
        )
        with self.assertRaises(UnsupportedNarrationLanguage):
            build_narration_plan(item, content, build_timeline(content))


class TtsBackendTests(SimpleTestCase):
    def test_fake_backend_receives_exact_text_voice_and_rate(self):
        plan = measured_plan()
        backend = DeterministicFakeTtsBackend(milliseconds_per_word=100)
        config = VoiceConfig(backend.name, "test-en", 165, 185)
        with tempfile.TemporaryDirectory() as directory:
            result, files, rates, tempo = synthesize_plan(
                plan, backend=backend, voice_config=config, workspace=directory
            )
            self.assertEqual([call[0] for call in backend.calls], [cue.text for cue in plan.cues])
            self.assertTrue(all(path.is_absolute() for path in files))
            self.assertEqual(rates, (165, 165))
            self.assertEqual(tempo, (1.0, 1.0))
            self.assertTrue(all(cue.audio_duration_ms for cue in result.cues))

    def test_measured_wav_duration_not_character_estimate_is_used(self):
        backend = DeterministicFakeTtsBackend(fixed_duration_ms=777)
        cue = NarrationCue("cue", "scene", "x", 0, 1000, 1000, "x")
        plan = NarrationPlan("en", 1200, (cue,))
        with tempfile.TemporaryDirectory() as directory:
            measured, _, _, _ = synthesize_plan(
                plan,
                backend=backend,
                voice_config=VoiceConfig(backend.name, "test", 165, 185),
                workspace=directory,
            )
        self.assertEqual(measured.cues[0].audio_duration_ms, 777)
        self.assertEqual(measured.cues[0].end_ms, 777)

    def test_small_rate_retry_is_bounded_and_overlong_cue_fails(self):
        backend = DeterministicFakeTtsBackend(fixed_duration_ms=1001)
        cue = NarrationCue("cue", "scene", "too long", 0, 1000, 1000, "too long")
        with tempfile.TemporaryDirectory() as directory, self.assertRaises(NarrationDoesNotFit):
            synthesize_plan(
                NarrationPlan("en", 1200, (cue,)),
                backend=backend,
                voice_config=VoiceConfig(backend.name, "test", 165, 185),
                workspace=directory,
            )
        self.assertEqual([call[3] for call in backend.calls], [165, 185])

    def test_local_wav_only_policy(self):
        backend = DeterministicFakeTtsBackend()
        with self.assertRaises(TtsError):
            backend.synthesize(
                "text", output_path="https://example.invalid/audio.wav",
                voice="test", speaking_rate=165,
            )

    def test_temporary_workspace_cleanup_is_caller_owned_and_effective(self):
        backend = DeterministicFakeTtsBackend()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            backend.synthesize("text", output_path=root / "cue.wav", voice="x", speaking_rate=165)
            self.assertTrue((root / "cue.wav").exists())
        self.assertFalse(root.exists())


class CaptionTests(SimpleTestCase):
    def test_one_ass_event_per_phrase_and_matching_times(self):
        plan = measured_plan()
        ass = render_ass(plan)
        self.assertEqual(ass.count("Dialogue:"), len(plan.cues))
        self.assertIn("0:00:00.20,0:00:00.80", ass)
        self.assertIn("First phrase.", ass)

    def test_ass_timestamp_is_deterministic(self):
        self.assertEqual(ass_timestamp(12_345), "0:00:12.34")

    def test_caption_wrap_is_at_most_two_lines(self):
        lines = wrap_caption("A readable phrase caption for a vertical social football video")
        self.assertLessEqual(len(lines), 2)
        self.assertTrue(all(len(line) <= 38 for line in lines))
        from PIL import ImageFont
        font = ImageFont.truetype("DejaVuSans-Bold.ttf", 52)
        self.assertTrue(
            all(font.getlength(line) <= CAPTION_MAX_WIDTH_PX for line in lines)
        )

    def test_wide_glyphs_cannot_escape_caption_width(self):
        with self.assertRaises(CaptionError):
            wrap_caption(" ".join(["WWWW"] * 10))

    def test_unreadable_long_caption_fails_instead_of_shrinking(self):
        with self.assertRaises(CaptionError):
            wrap_caption(" ".join(["unreadable"] * 20))

    def test_safe_zone_high_contrast_style_is_explicit(self):
        ass = render_ass(measured_plan())
        self.assertIn("PlayResX: 1080", ass)
        self.assertIn("PlayResY: 1920", ass)
        self.assertIn("&H00FFFFFF", ass)
        self.assertIn(f",{CAPTION_MARGIN_V},1", ass)

    def test_caption_text_contains_no_raw_iso(self):
        self.assertNotIn("2026-09-03T", render_ass(measured_plan()))


class AudioTimelineCommandTests(SimpleTestCase):
    def test_timeline_places_cues_pads_trims_and_normalizes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            files = [make_wav(root / "one.wav", 600), make_wav(root / "two.wav", 600)]
            output = root / "timeline.wav"

            def complete(args, **kwargs):
                make_wav(args[-1], 4000)
                return SimpleNamespace(returncode=0, stdout="", stderr="")

            with patch("subprocess.run", side_effect=complete) as run:
                assemble_audio_timeline(
                    files, measured_plan().cues, output, timeline_duration_ms=4000
                )
            command = run.call_args.args[0]
            filters = command[command.index("-filter_complex") + 1]
            self.assertIn("adelay=200", filters)
            self.assertIn("adelay=1800", filters)
            self.assertIn("apad", filters)
            self.assertIn("atrim=duration=4.000", filters)
            self.assertIn("loudnorm=I=-16:TP=-3", filters)
            self.assertIn("alimiter=limit=0.707946:level=false", filters)
            self.assertEqual(wav_duration_ms(output), 4000)
            self.assertIs(run.call_args.kwargs["shell"], False)

    def test_mux_uses_fixed_ass_filter_and_one_mono_aac_track(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "source.mp4"
            video.write_bytes(b"video")
            audio = make_wav(root / "audio.wav", 4000)
            captions = root / "captions.ass"
            captions.write_text(render_ass(measured_plan()))
            output = root / "final.mp4"

            def complete(args, **kwargs):
                Path(args[-1]).write_bytes(b"final")
                return SimpleNamespace(returncode=0, stdout="", stderr="")

            with patch("subprocess.run", side_effect=complete) as run:
                mux_burned_captions(
                    video, audio, captions, output, timeline_duration_ms=4000
                )
            command = run.call_args.args[0]
            self.assertEqual(command[command.index("-vf") + 1], "ass=captions.ass")
            self.assertIn("aac", command)
            self.assertIn("48000", command)
            self.assertIn("-frames:v", command)
            self.assertIs(run.call_args.kwargs["shell"], False)

    def test_url_input_is_rejected(self):
        with self.assertRaisesRegex(AudioMediaError, "local"):
            mux_burned_captions(
                "https://example.invalid/source.mp4", "audio.wav", "captions.ass",
                "final.mp4", timeline_duration_ms=1000,
            )


class SourceRenderValidationTests(TestCase):
    def setUp(self):
        self.item = ContentItem.objects.create(
            content_key="source-validation",
            content_type=ContentItem.ContentType.PREDICTION_OF_DAY,
            status=ContentItem.Status.RENDERED,
            title="Title", hook="Hook", script_text="Stored script long enough.",
            structured_payload=audio_payload(), payload_version="content.v1",
        )

    def source(self, *, status=ContentRender.Status.SUCCEEDED, item=None, sha=None):
        return ContentRender.objects.create(
            render_key=f"source:{ContentRender.objects.count()}",
            content_item=item or self.item,
            status=status,
            renderer_name="magicscore_vertical",
            renderer_version="fc005c.v1",
            width=1080, height=1920, fps=30, duration_ms=20400,
            artifact_path="artifacts/content/renders/source.mp4",
            artifact_sha256=sha or hashlib.sha256(b"source").hexdigest(),
        )

    def metadata(self, **overrides):
        values = dict(width=1080, height=1920, fps=30.0, duration_ms=20400,
                      codec="h264", audio_stream_count=0, pixel_format="yuv420p")
        values.update(overrides)
        return VideoMetadata(**values)

    def test_valid_source_is_resolved_and_verified(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "artifacts/content/renders/source.mp4"
            path.parent.mkdir(parents=True)
            path.write_bytes(b"source")
            with patch("content_engine.audio.validation.probe_video", return_value=self.metadata()):
                resolved, metadata = resolve_source_render(
                    self.item, self.source(), artifact_root=directory
                )
        self.assertEqual(resolved.name, "source.mp4")
        self.assertEqual(metadata.duration_ms, 20400)

    def test_failed_and_missing_source_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(AudioRenderValidationError):
                resolve_source_render(
                    self.item, self.source(status=ContentRender.Status.FAILED),
                    artifact_root=directory,
                )
            with self.assertRaises(AudioRenderValidationError):
                resolve_source_render(self.item, self.source(), artifact_root=directory)

    def test_hash_mismatch_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "artifacts/content/renders/source.mp4"
            path.parent.mkdir(parents=True)
            path.write_bytes(b"tampered")
            with self.assertRaisesRegex(AudioRenderValidationError, "SHA"):
                resolve_source_render(self.item, self.source(), artifact_root=directory)

    def test_wrong_resolution_fps_and_item_are_rejected(self):
        other = ContentItem.objects.create(
            content_key="other-item", content_type=ContentItem.ContentType.MATCH_PREVIEW,
            status=ContentItem.Status.RENDERED, structured_payload={},
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "artifacts/content/renders/source.mp4"
            path.parent.mkdir(parents=True)
            path.write_bytes(b"source")
            with patch("content_engine.audio.validation.probe_video", return_value=self.metadata(width=720)):
                with self.assertRaises(AudioRenderValidationError):
                    resolve_source_render(self.item, self.source(), artifact_root=directory)
            with patch("content_engine.audio.validation.probe_video", return_value=self.metadata(fps=25)):
                with self.assertRaises(AudioRenderValidationError):
                    resolve_source_render(self.item, self.source(), artifact_root=directory)
            with self.assertRaisesRegex(AudioRenderValidationError, "another"):
                resolve_source_render(self.item, self.source(item=other), artifact_root=directory)

    def test_final_requires_one_aac_48khz_stream(self):
        good = self.metadata(
            audio_stream_count=1, audio_codec="aac", audio_sample_rate=48000,
            audio_channels=1,
        )
        with patch("content_engine.audio.validation.probe_video", return_value=good):
            validated = validate_final_video("final.mp4", expected_duration_ms=20400)
        self.assertEqual(validated.audio_channels, 1)
        for bad in (
            self.metadata(audio_stream_count=0),
            self.metadata(audio_stream_count=1, audio_codec="mp3", audio_sample_rate=48000),
            self.metadata(audio_stream_count=1, audio_codec="aac", audio_sample_rate=44100),
        ):
            with patch("content_engine.audio.validation.probe_video", return_value=bad):
                with self.assertRaises(AudioRenderValidationError):
                    validate_final_video("final.mp4", expected_duration_ms=20400)


class AudioRenderLifecycleTests(TestCase):
    def setUp(self):
        self.item = ContentItem.objects.create(
            content_key=f"audio-lifecycle:{ContentItem.objects.count()}",
            content_type=ContentItem.ContentType.PREDICTION_OF_DAY,
            status=ContentItem.Status.RENDERED,
            title="North City vs South United", hook="Stored hook",
            script_text="A deterministic synthetic script used for audio lifecycle tests.",
            structured_payload=audio_payload(), payload_version="content.v1",
        )
        self.source = ContentRender.objects.create(
            render_key="source:fc005c:lifecycle",
            content_item=self.item, status=ContentRender.Status.SUCCEEDED,
            renderer_name="magicscore_vertical", renderer_version="fc005c.v1",
            width=1080, height=1920, fps=30, duration_ms=20400,
            artifact_path="artifacts/content/renders/source.mp4",
            artifact_sha256="a" * 64,
        )
        self.final_metadata = VideoMetadata(
            1080, 1920, 30.0, 20400, "h264", 1, "yuv420p", "aac", 48000, 1
        )

    def run_render(self, root, *, render_key="final:fc006:1", fail=False):
        source_path = Path(root) / "source.mp4"
        source_path.write_bytes(b"source")
        backend = DeterministicFakeTtsBackend(milliseconds_per_word=70)

        def assemble(_files, _cues, output, **_kwargs):
            if fail:
                raise AudioMediaError("synthetic assembly failure")
            make_wav(output, 20400)

        def mux(_source, _audio, _captions, output, **_kwargs):
            Path(output).parent.mkdir(parents=True, exist_ok=True)
            Path(output).write_bytes(b"final-video")

        with patch(
            "content_engine.audio.renderer.resolve_source_render",
            return_value=(source_path, VideoMetadata(1080, 1920, 30.0, 20400, "h264", 0, "yuv420p")),
        ), patch(
            "content_engine.audio.renderer.assemble_audio_timeline", side_effect=assemble
        ), patch(
            "content_engine.audio.renderer.mux_burned_captions", side_effect=mux
        ), patch(
            "content_engine.audio.renderer.validate_final_video",
            return_value=self.final_metadata,
        ):
            return render_audiovisual_video(
                self.item,
                source_render=self.source,
                render_key=render_key,
                artifact_root=root,
                tts_backend=backend,
                voice_config=VoiceConfig(backend.name, "test-en", 165, 185),
                now=datetime(2026, 9, 2, tzinfo=timezone.utc),
                allow_prototype_music=True,
            )

    def test_new_success_is_persisted_source_untouched_and_item_stays_rendered(self):
        with tempfile.TemporaryDirectory() as root:
            render = self.run_render(root)
            self.source.refresh_from_db()
            self.item.refresh_from_db()
            self.assertEqual(render.status, ContentRender.Status.SUCCEEDED)
            self.assertEqual(render.renderer_version, RENDERER_VERSION)
            self.assertNotEqual(render.pk, self.source.pk)
            self.assertEqual(self.source.renderer_version, "fc005c.v1")
            self.assertEqual(self.item.status, ContentItem.Status.RENDERED)
            self.assertEqual(PublicationJob.objects.count(), 0)
            self.assertTrue((Path(root) / render.artifact_path).is_file())

    def test_failure_is_auditable_without_fake_metadata_or_item_regression(self):
        with tempfile.TemporaryDirectory() as root, self.assertRaises(AudioRenderError) as raised:
            self.run_render(root, render_key="final:fc006:failure", fail=True)
        render = ContentRender.objects.get(pk=raised.exception.render.pk)
        self.item.refresh_from_db()
        self.assertEqual(render.status, ContentRender.Status.FAILED)
        self.assertEqual(render.artifact_path, "")
        self.assertEqual(render.artifact_sha256, "")
        self.assertIsNone(render.duration_ms)
        self.assertEqual(self.item.status, ContentItem.Status.RENDERED)

    def test_successful_key_is_idempotent_and_retry_uses_new_key(self):
        with tempfile.TemporaryDirectory() as root:
            first = self.run_render(root, render_key="final:idempotent")
            second = render_audiovisual_video(
                self.item,
                source_render=self.source,
                render_key="final:idempotent",
                artifact_root=root,
            )
        self.assertEqual(first.pk, second.pk)

    def test_manifest_records_provenance_without_paths_or_provider_data(self):
        with tempfile.TemporaryDirectory() as root:
            render = self.run_render(root, render_key="final:manifest")
            logical = manifest_logical_path(
                self.item, "final:manifest", datetime(2026, 9, 2, tzinfo=timezone.utc)
            )
            data = json.loads((Path(root) / logical).read_text())
            self.assertEqual(data["source_render_id"], self.source.pk)
            self.assertEqual(data["source_renderer_version"], "fc005c.v1")
            self.assertEqual(data["final_render_key"], render.render_key)
            self.assertEqual(data["tts_backend"], "fake-test-tts")
            self.assertEqual(data["tts_runtime_version"], "1")
            self.assertEqual(data["tts_model_variant"], "fake-test-tts")
            self.assertIsNone(data["tts_model_revision"])
            self.assertTrue(all("tempo_adjustment" in cue for cue in data["cue_list"]))
            self.assertEqual(data["voice"], "test-en")
            self.assertEqual(data["timeline_duration_ms"], 20400)
            self.assertEqual(data["visual_theme"], "neon_analytics")
            self.assertEqual(data["motion_profile"], "probability_pulse")
            self.assertEqual(data["music_theme"], "electronic_technology")
            self.assertEqual(data["music_source_type"], "procedural_prototype")
            self.assertEqual(data["music_generator_version"], "magicscore-procedural-prototype.v1")
            self.assertEqual(len(data["music_sha256"]), 64)
            self.assertEqual(data["music_mix_policy"], "cue-window-smooth-duck.v1")
            self.assertIn("duck_gain", data["ducking_policy"])
            self.assertIsNone(data["music_asset"])
            self.assertTrue(data["voice_is_fake"])
            self.assertFalse(data["production_eligible"])
            self.assertEqual(data["final_mix_clipped_samples"], 0)
            self.assertLess(data["final_mix_peak"], 1.0)
            serialized = json.dumps(data)
            self.assertNotIn(str(Path(root).resolve()), serialized)
            self.assertNotIn("provider", serialized.lower())
            self.assertNotIn("token", serialized.lower())

    def test_manifest_json_is_stable_for_same_value(self):
        payload = {"z": 1, "a": [2, 3]}
        self.assertEqual(_json_bytes(payload), _json_bytes(payload))
        self.assertTrue(_json_bytes(payload).startswith(b'{\n  "a"'))


class AudioBoundaryTests(SimpleTestCase):
    def test_audio_package_imports_no_upstream_execution_or_external_clients(self):
        package = Path(__file__).resolve().parents[2] / "content_engine" / "audio"
        forbidden = (
            "football", "predictions", "data_collector", "openai", "telegram",
            "requests", "httpx", "social",
        )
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

    def test_audio_source_has_no_network_or_shell_escape_markers(self):
        package = Path(__file__).resolve().parents[2] / "content_engine" / "audio"
        forbidden = ("shell" + "=True", "http" + "://", "https" + "://", "api_key")
        violations = []
        for path in package.glob("*.py"):
            source = path.read_text(encoding="utf-8").lower()
            for marker in forbidden:
                if marker in source:
                    violations.append(f"{path.name}: {marker}")
        self.assertEqual(violations, [])
