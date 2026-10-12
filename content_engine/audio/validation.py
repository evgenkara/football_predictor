"""Source and final media validation for downstream FC-006 rendering."""

from pathlib import Path

from content_engine.models import ContentItem, ContentRender
from content_engine.rendering.design import FPS, FRAME_HEIGHT, FRAME_WIDTH
from content_engine.rendering.ffmpeg import probe_video
from content_engine.rendering.renderer import sha256_file


class AudioRenderValidationError(Exception):
    pass


def resolve_source_render(content_item, source_render, *, artifact_root, ffprobe_binary="ffprobe"):
    if not isinstance(content_item, ContentItem) or content_item.pk is None:
        raise AudioRenderValidationError("A persisted ContentItem is required.")
    if not isinstance(source_render, ContentRender) or source_render.pk is None:
        raise AudioRenderValidationError("A persisted source ContentRender is required.")
    if source_render.content_item_id != content_item.pk:
        raise AudioRenderValidationError("Source render belongs to another ContentItem.")
    if source_render.status != ContentRender.Status.SUCCEEDED:
        raise AudioRenderValidationError("Source render must have succeeded.")
    if source_render.renderer_name != "magicscore_vertical" or source_render.renderer_version not in {
        "fc005c.v1",
        "fc007a1.visual.v1",
        "fc007b2.visual.v1",
    }:
        raise AudioRenderValidationError("Source render must be a supported Magicscore visual baseline.")
    root = Path(artifact_root).resolve()
    path = (root / source_render.artifact_path).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise AudioRenderValidationError("Source render artifact is missing or unsafe.")
    if sha256_file(path) != source_render.artifact_sha256:
        raise AudioRenderValidationError("Source render SHA-256 does not match.")
    metadata = probe_video(path, ffprobe_binary=ffprobe_binary)
    if (metadata.width, metadata.height) != (FRAME_WIDTH, FRAME_HEIGHT):
        raise AudioRenderValidationError("Source render dimensions are not 1080x1920.")
    if metadata.codec != "h264" or metadata.pixel_format != "yuv420p":
        raise AudioRenderValidationError("Source render is not H.264/yuv420p.")
    if abs(metadata.fps - FPS) > 0.01:
        raise AudioRenderValidationError("Source render is not 30 fps.")
    if metadata.duration_ms <= 0 or metadata.audio_stream_count != 0:
        raise AudioRenderValidationError("Source render must be positive-duration silent video.")
    if source_render.duration_ms and abs(metadata.duration_ms - source_render.duration_ms) > 2:
        raise AudioRenderValidationError("Source duration does not match persisted metadata.")
    return path, metadata


def validate_final_video(path, *, expected_duration_ms, ffprobe_binary="ffprobe"):
    metadata = probe_video(path, ffprobe_binary=ffprobe_binary)
    if (metadata.width, metadata.height) != (FRAME_WIDTH, FRAME_HEIGHT):
        raise AudioRenderValidationError("Final dimensions are not 1080x1920.")
    if metadata.codec != "h264" or metadata.pixel_format != "yuv420p":
        raise AudioRenderValidationError("Final video is not H.264/yuv420p.")
    if abs(metadata.fps - FPS) > 0.01:
        raise AudioRenderValidationError("Final video is not 30 fps.")
    if metadata.audio_stream_count != 1:
        raise AudioRenderValidationError("Final video must contain exactly one audio stream.")
    if metadata.audio_codec != "aac" or metadata.audio_sample_rate != 48_000:
        raise AudioRenderValidationError("Final audio must be AAC at 48 kHz.")
    if abs(metadata.duration_ms - expected_duration_ms) > 2:
        raise AudioRenderValidationError("Final duration does not match the visual timeline.")
    return metadata
