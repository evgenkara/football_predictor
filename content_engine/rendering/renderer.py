"""Application orchestration for one audited FC-005C motion render attempt."""

from datetime import datetime
import hashlib
from pathlib import Path
import re
import tempfile

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from content_engine.assets.resolver import resolve_team_crest_set, resolve_team_crests
from content_engine.models import ContentItem, ContentRender
from content_engine.presentation import get_presentation_profile
from content_engine.rendering.design import FPS, FRAME_HEIGHT, FRAME_WIDTH
from content_engine.rendering.ffmpeg import MediaToolError, encode_frame_sequence, probe_video
from content_engine.rendering.frames import render_timeline_frames
from content_engine.rendering.presentation import RenderPresentationContext
from content_engine.rendering.scenes import build_timeline
from content_engine.rendering.validation import RenderInputError, validate_content_item
from content_engine.services.renders import create_render_attempt


RENDERER_NAME = "magicscore_vertical"
RENDERER_VERSION = "fc007b2.visual.v1"
MAX_ERROR_LENGTH = 500


class RenderError(Exception):
    """A controlled render-attempt failure."""

    def __init__(self, message, *, render=None):
        super().__init__(message)
        self.render = render


def sha256_file(path, *, chunk_size=1024 * 1024):
    digest = hashlib.sha256()
    with Path(path).open("rb") as artifact:
        for chunk in iter(lambda: artifact.read(chunk_size), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _safe_component(value):
    cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "-", value).strip("-._")
    return cleaned[:70] or "render"


def _artifact_logical_path(content_key, render_key, now):
    identity = hashlib.sha256(f"{content_key}\0{render_key}".encode()).hexdigest()[:16]
    filename = f"{_safe_component(content_key)}--{_safe_component(render_key)}--{identity}.mp4"
    return Path("artifacts") / "content" / "renders" / f"{now:%Y}" / f"{now:%m}" / filename


def _fail_render(render, content_item, exc):
    message = f"{type(exc).__name__}: {exc}"[:MAX_ERROR_LENGTH]
    finished_at = timezone.now()
    with transaction.atomic():
        render.status = ContentRender.Status.FAILED
        render.error_message = message
        render.finished_at = finished_at
        render.width = None
        render.height = None
        render.fps = None
        render.duration_ms = None
        render.artifact_path = ""
        render.artifact_sha256 = ""
        render.save()
        stored_item = ContentItem.objects.select_for_update().get(pk=content_item.pk)
        if stored_item.status == ContentItem.Status.RENDERING:
            stored_item.status = ContentItem.Status.READY
            stored_item.save(update_fields=["status", "updated_at"])
            content_item.status = ContentItem.Status.READY
    return message


def _validate_metadata(metadata, expected_duration_ms):
    if metadata.width != FRAME_WIDTH or metadata.height != FRAME_HEIGHT:
        raise MediaToolError("Rendered video dimensions are not 1080x1920.")
    if metadata.codec != "h264":
        raise MediaToolError("Rendered video codec is not H.264.")
    if abs(metadata.fps - FPS) > 0.01:
        raise MediaToolError("Rendered video frame rate is not 30 fps.")
    if metadata.pixel_format != "yuv420p":
        raise MediaToolError("Rendered video pixel format is not yuv420p.")
    if metadata.audio_stream_count != 0:
        raise MediaToolError("Rendered video must be silent.")
    if abs(metadata.duration_ms - expected_duration_ms) > 2:
        raise MediaToolError("Rendered video duration does not match its immutable timeline.")


def render_vertical_video(
    content_item,
    *,
    render_key,
    artifact_root=None,
    asset_root=None,
    presentation_context=None,
    now=None,
    ffmpeg_binary="ffmpeg",
    ffprobe_binary="ffprobe",
    timeout=120,
):
    """Render one READY match item using pre-approved local crest assets."""

    if not isinstance(content_item, ContentItem) or content_item.pk is None:
        raise RenderError("A persisted ContentItem is required.")
    if not isinstance(render_key, str) or not render_key.strip():
        raise RenderError("A non-empty render_key is required.")
    existing = ContentRender.objects.filter(render_key=render_key).first()
    if existing is not None:
        if (
            existing.content_item_id == content_item.pk
            and existing.status == ContentRender.Status.SUCCEEDED
        ):
            return existing
        raise RenderError("render_key already identifies another render attempt.", render=existing)

    render = create_render_attempt(
        render_key=render_key,
        content_item=content_item,
        status=ContentRender.Status.QUEUED,
        renderer_name=RENDERER_NAME,
        renderer_version=RENDERER_VERSION,
    )
    artifact_path = None
    try:
        with transaction.atomic():
            stored_item = ContentItem.objects.select_for_update().get(pk=content_item.pk)
            render.status = ContentRender.Status.RENDERING
            render.started_at = timezone.now()
            render.save(update_fields=["status", "started_at"])
            render.refresh_from_db()
            validated = validate_content_item(
                stored_item,
                presentation_context=presentation_context or RenderPresentationContext(),
            )
            if validated.content_type in {
                ContentItem.ContentType.WEEKEND_RADAR,
                ContentItem.ContentType.ROUND_IN_60,
            }:
                multi_matches = (
                    validated.format_data.matches
                    if validated.content_type == ContentItem.ContentType.WEEKEND_RADAR
                    else validated.format_data.result_matches
                )
                team_ids = tuple(
                    team_id
                    for fixture in multi_matches
                    for team_id in (fixture.home_team_id, fixture.away_team_id)
                )
                assets = resolve_team_crest_set(team_ids, asset_root=asset_root)
            else:
                home_team_id = validated.match.home_team_id
                away_team_id = validated.match.away_team_id
                if (home_team_id is None or away_team_id is None) and stored_item.primary_match_id:
                    # content.v1 predates explicit team IDs. Read only canonical FK IDs;
                    # names and all presentation facts remain payload-owned.
                    canonical_match = stored_item.primary_match
                    home_team_id = canonical_match.home_team_id
                    away_team_id = canonical_match.away_team_id
                assets = resolve_team_crests(
                    home_team_id=home_team_id,
                    away_team_id=away_team_id,
                    asset_root=asset_root,
                )
            stored_item.status = ContentItem.Status.RENDERING
            stored_item.save(update_fields=["status", "updated_at"])
            content_item.status = ContentItem.Status.RENDERING

        timeline = build_timeline(validated)
        presentation_profile = get_presentation_profile(validated.content_type)
        render_time = now or timezone.now()
        if not isinstance(render_time, datetime) or render_time.tzinfo is None:
            raise RenderInputError("now must be a timezone-aware datetime.")
        logical_path = _artifact_logical_path(content_item.content_key, render_key, render_time)
        root = Path(artifact_root) if artifact_root is not None else Path(settings.BASE_DIR)
        artifact_path = root / logical_path

        with tempfile.TemporaryDirectory(prefix="magicscore-render-") as workspace_name:
            workspace = Path(workspace_name)
            frames = render_timeline_frames(
                timeline,
                workspace,
                fps=FPS,
                assets=assets,
                presentation_profile=presentation_profile,
            )
            encode_frame_sequence(
                frames,
                artifact_path,
                ffmpeg_binary=ffmpeg_binary,
                fps=FPS,
                timeout=timeout,
            )

        metadata = probe_video(artifact_path, ffprobe_binary=ffprobe_binary)
        _validate_metadata(metadata, timeline.duration_ms)
        artifact_hash = sha256_file(artifact_path)

        with transaction.atomic():
            render.status = ContentRender.Status.SUCCEEDED
            render.width = metadata.width
            render.height = metadata.height
            render.fps = metadata.fps
            render.duration_ms = metadata.duration_ms
            render.artifact_path = logical_path.as_posix()
            render.artifact_sha256 = artifact_hash
            render.error_message = ""
            render.finished_at = timezone.now()
            render.save()
            stored_item = ContentItem.objects.select_for_update().get(pk=content_item.pk)
            stored_item.status = ContentItem.Status.RENDERED
            stored_item.save(update_fields=["status", "updated_at"])
            content_item.status = ContentItem.Status.RENDERED
        return render
    except Exception as exc:
        if artifact_path is not None and artifact_path.is_file():
            artifact_path.unlink()
            parent = artifact_path.parent
            root = Path(artifact_root) if artifact_root is not None else Path(settings.BASE_DIR)
            while parent != root and parent.exists():
                try:
                    parent.rmdir()
                except OSError:
                    break
                parent = parent.parent
        message = _fail_render(render, content_item, exc)
        raise RenderError(message, render=render) from exc
