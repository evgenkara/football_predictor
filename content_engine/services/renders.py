from django.core.exceptions import ValidationError

from content_engine.models import ContentItem, ContentRender


def create_render_attempt(
    *,
    render_key,
    content_item,
    render_type=ContentRender.RenderType.VERTICAL_VIDEO,
    status=ContentRender.Status.QUEUED,
    renderer_name="",
    renderer_version="",
    width=None,
    height=None,
    fps=None,
    duration_ms=None,
    artifact_path="",
    artifact_sha256="",
    error_message="",
    started_at=None,
    finished_at=None,
):
    """Persist render metadata only; no renderer or filesystem is invoked."""

    if not isinstance(content_item, ContentItem) or content_item.pk is None:
        raise ValidationError("A persisted ContentItem is required.")
    render = ContentRender(
        render_key=render_key,
        content_item=content_item,
        render_type=render_type,
        status=status,
        renderer_name=renderer_name,
        renderer_version=renderer_version,
        width=width,
        height=height,
        fps=fps,
        duration_ms=duration_ms,
        artifact_path=artifact_path,
        artifact_sha256=artifact_sha256,
        error_message=error_message,
        started_at=started_at,
        finished_at=finished_at,
    )
    render.save()
    return render

