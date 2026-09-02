"""Audited FC-006 orchestration downstream of one successful FC-005C render."""

from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import tempfile

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from content_engine.audio.captions import write_ass
from content_engine.audio.ffmpeg import assemble_audio_timeline, mux_burned_captions
from content_engine.audio.models import NeuralVoiceConfig, VoiceConfig
from content_engine.audio.narration import build_narration_plan
from content_engine.audio.tts import (
    ChatterboxTtsBackend,
    EspeakNgBackend,
    synthesize_plan,
    wav_duration_ms,
)
from content_engine.audio.validation import resolve_source_render, validate_final_video
from content_engine.models import ContentItem, ContentRender
from content_engine.rendering.presentation import RenderPresentationContext
from content_engine.rendering.renderer import sha256_file
from content_engine.rendering.scenes import build_timeline
from content_engine.rendering.validation import validate_content_item
from content_engine.services.renders import create_render_attempt


RENDERER_NAME = "magicscore_vertical"
RENDERER_VERSION = "fc006b.v1"
DEFAULT_VOICE_CONFIG = VoiceConfig(
    backend="espeak-ng",
    voice="en-us",
    speaking_rate=165,
    maximum_speaking_rate=185,
    language="en",
)
MAX_ERROR_LENGTH = 500


class AudioRenderError(Exception):
    def __init__(self, message, *, render=None):
        super().__init__(message)
        self.render = render


def _safe_component(value):
    cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "-", value).strip("-._")
    return cleaned[:70] or "render"


def _identity(content_key, render_key):
    return hashlib.sha256(f"{content_key}\0{render_key}".encode()).hexdigest()[:16]


def _artifact_paths(content_key, render_key, now):
    stem = (
        f"{_safe_component(content_key)}--{_safe_component(render_key)}--"
        f"{_identity(content_key, render_key)}"
    )
    month = Path(f"{now:%Y}") / f"{now:%m}"
    return {
        "video": Path("artifacts/content/renders") / month / f"{stem}.mp4",
        "audio": Path("artifacts/content/audio") / month / f"{stem}.wav",
        "captions": Path("artifacts/content/captions") / month / f"{stem}.ass",
        "manifest": Path("artifacts/content/manifests") / month / f"{stem}.json",
    }


def _json_bytes(payload):
    return (json.dumps(payload, sort_keys=True, indent=2, ensure_ascii=True) + "\n").encode()


def _manifest(
    *, content_item, source_render, final_render, plan, voice_config,
    backend, used_rates, tempo_adjustments, audio_sha256, caption_sha256, final_sha256,
):
    backend_metadata = backend.manifest_metadata
    return {
        "audio_sha256": audio_sha256,
        "caption_sha256": caption_sha256,
        "content_item_id": content_item.pk,
        "content_key": content_item.content_key,
        "cue_list": [
            {
                "audio_duration_ms": cue.audio_duration_ms,
                "caption_text": cue.caption_text,
                "end_ms": cue.end_ms,
                "key": cue.key,
                "scene_key": cue.scene_key,
                "speaking_rate": rate,
                "start_ms": cue.start_ms,
                "tempo_adjustment": tempo_adjustment,
                "text": cue.text,
            }
            for cue, rate, tempo_adjustment in zip(
                plan.cues, used_rates, tempo_adjustments
            )
        ],
        "final_render_key": final_render.render_key,
        "final_video_sha256": final_sha256,
        "language": voice_config.language,
        "source_render_id": source_render.pk,
        "source_render_key": source_render.render_key,
        "source_render_sha256": source_render.artifact_sha256,
        "source_renderer_name": source_render.renderer_name,
        "source_renderer_version": source_render.renderer_version,
        "speaking_rate": voice_config.speaking_rate,
        "speaking_rate_maximum": voice_config.maximum_speaking_rate,
        "timeline_duration_ms": plan.timeline_duration_ms,
        "tempo_adjustments": {
            cue.key: factor
            for cue, factor in zip(plan.cues, tempo_adjustments)
            if factor != 1.0
        },
        "tts_backend": backend.name,
        "tts_backend_version": backend.version,
        "tts_device": backend_metadata["tts_device"],
        "tts_model_repository": backend_metadata["tts_model_repository"],
        "tts_model_revision": backend_metadata["tts_model_revision"],
        "tts_model_variant": backend_metadata["tts_model_variant"],
        "tts_runtime_version": backend_metadata["tts_runtime_version"],
        "generation_parameters": backend_metadata["generation_parameters"],
        "playback_tempo": backend_metadata["playback_tempo"],
        "seed": backend_metadata["seed"],
        "voice_profile": backend_metadata["voice_profile"],
        "voice": voice_config.voice,
    }


def _fail_render(render, exc):
    message = f"{type(exc).__name__}: {exc}"[:MAX_ERROR_LENGTH]
    render.status = ContentRender.Status.FAILED
    render.error_message = message
    render.finished_at = timezone.now()
    render.width = None
    render.height = None
    render.fps = None
    render.duration_ms = None
    render.artifact_path = ""
    render.artifact_sha256 = ""
    render.save()
    return message


def render_audiovisual_video(
    content_item,
    *,
    source_render,
    render_key,
    artifact_root=None,
    tts_backend=None,
    voice_config=DEFAULT_VOICE_CONFIG,
    presentation_context=None,
    now=None,
    ffmpeg_binary="ffmpeg",
    ffprobe_binary="ffprobe",
    timeout=180,
):
    """Create one new voice-and-burned-caption render without mutating its source."""

    if not isinstance(content_item, ContentItem) or content_item.pk is None:
        raise AudioRenderError("A persisted ContentItem is required.")
    if not isinstance(render_key, str) or not render_key.strip():
        raise AudioRenderError("A non-empty render_key is required.")
    existing = ContentRender.objects.filter(render_key=render_key).first()
    if existing is not None:
        if (
            existing.content_item_id == content_item.pk
            and existing.renderer_name == RENDERER_NAME
            and existing.renderer_version == RENDERER_VERSION
            and existing.status == ContentRender.Status.SUCCEEDED
        ):
            return existing
        raise AudioRenderError(
            "render_key already identifies another render attempt.", render=existing
        )

    render = create_render_attempt(
        render_key=render_key,
        content_item=content_item,
        status=ContentRender.Status.QUEUED,
        renderer_name=RENDERER_NAME,
        renderer_version=RENDERER_VERSION,
    )
    root = Path(artifact_root or settings.BASE_DIR).resolve()
    written = []
    try:
        render.status = ContentRender.Status.RENDERING
        render.started_at = timezone.now()
        render.save(update_fields=["status", "started_at"])

        source_path, source_metadata = resolve_source_render(
            content_item, source_render, artifact_root=root,
            ffprobe_binary=ffprobe_binary,
        )
        resolved_presentation = presentation_context or RenderPresentationContext()
        validated = validate_content_item(
            content_item,
            presentation_context=resolved_presentation,
            allowed_statuses=(ContentItem.Status.RENDERED,),
        )
        timeline = build_timeline(validated)
        if abs(timeline.duration_ms - source_metadata.duration_ms) > 2:
            raise AudioRenderError(
                "content.v1 timeline no longer matches the source visual render."
            )
        plan = build_narration_plan(
            content_item,
            validated,
            timeline,
            presentation_timezone=resolved_presentation.timezone,
        )
        if tts_backend is not None:
            backend = tts_backend
        elif isinstance(voice_config, NeuralVoiceConfig):
            backend = ChatterboxTtsBackend(voice_config)
        else:
            backend = EspeakNgBackend()
        if voice_config.language != content_item.language:
            raise AudioRenderError("Voice language must match ContentItem.language.")

        render_time = now or timezone.now()
        if not isinstance(render_time, datetime) or render_time.tzinfo is None:
            raise AudioRenderError("now must be a timezone-aware datetime.")
        logical = _artifact_paths(content_item.content_key, render_key, render_time)
        paths = {key: (root / path).resolve() for key, path in logical.items()}
        if any(not path.is_relative_to(root) for path in paths.values()):
            raise AudioRenderError("Generated artifact path escapes its root.")
        if any(path.exists() for path in paths.values()):
            raise AudioRenderError("Refusing to overwrite existing FC-006 artifacts.")

        with tempfile.TemporaryDirectory(prefix="magicscore-audio-") as workspace_name:
            measured_plan, cue_files, used_rates, tempo_adjustments = synthesize_plan(
                plan,
                backend=backend,
                voice_config=voice_config,
                workspace=workspace_name,
                ffmpeg_binary=ffmpeg_binary,
                timeout=min(timeout, 120),
            )
            write_ass(measured_plan, paths["captions"])
            written.append(paths["captions"])
            assemble_audio_timeline(
                cue_files,
                measured_plan.cues,
                paths["audio"],
                timeline_duration_ms=timeline.duration_ms,
                ffmpeg_binary=ffmpeg_binary,
                timeout=timeout,
            )
            written.append(paths["audio"])
            if abs(wav_duration_ms(paths["audio"]) - timeline.duration_ms) > 1:
                raise AudioRenderError("Assembled audio does not exactly match the timeline.")
            mux_burned_captions(
                source_path,
                paths["audio"],
                paths["captions"],
                paths["video"],
                timeline_duration_ms=timeline.duration_ms,
                ffmpeg_binary=ffmpeg_binary,
                timeout=timeout,
            )
            written.append(paths["video"])

        final_metadata = validate_final_video(
            paths["video"],
            expected_duration_ms=timeline.duration_ms,
            ffprobe_binary=ffprobe_binary,
        )
        audio_hash = sha256_file(paths["audio"])
        caption_hash = sha256_file(paths["captions"])
        final_hash = sha256_file(paths["video"])
        manifest = _manifest(
            content_item=content_item,
            source_render=source_render,
            final_render=render,
            plan=measured_plan,
            voice_config=voice_config,
            backend=backend,
            used_rates=used_rates,
            tempo_adjustments=tempo_adjustments,
            audio_sha256=audio_hash,
            caption_sha256=caption_hash,
            final_sha256=final_hash,
        )
        paths["manifest"].parent.mkdir(parents=True, exist_ok=True)
        paths["manifest"].write_bytes(_json_bytes(manifest))
        written.append(paths["manifest"])

        with transaction.atomic():
            render.status = ContentRender.Status.SUCCEEDED
            render.width = final_metadata.width
            render.height = final_metadata.height
            render.fps = final_metadata.fps
            render.duration_ms = final_metadata.duration_ms
            render.artifact_path = logical["video"].as_posix()
            render.artifact_sha256 = final_hash
            render.error_message = ""
            render.finished_at = timezone.now()
            render.save()
        return render
    except Exception as exc:
        for path in reversed(written):
            if path.is_file():
                path.unlink()
        message = _fail_render(render, exc)
        raise AudioRenderError(message, render=render) from exc


def manifest_logical_path(content_item, render_key, now):
    """Expose deterministic manifest identity for callers and tests."""

    return _artifact_paths(content_item.content_key, render_key, now)["manifest"]
