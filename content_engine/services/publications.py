from django.core.exceptions import ValidationError

from content_engine.models import ContentRender, PublicationJob


def create_publication_job(
    *,
    publication_key,
    render,
    platform,
    status=PublicationJob.Status.DRAFT,
    caption_text="",
    scheduled_for=None,
    published_at=None,
    external_post_id="",
    external_url="",
    attempt_count=0,
    last_error="",
):
    """Persist publication intent only; no platform client is invoked."""

    if not isinstance(render, ContentRender) or render.pk is None:
        raise ValidationError("A persisted ContentRender is required.")
    job = PublicationJob(
        publication_key=publication_key,
        render=render,
        platform=platform,
        status=status,
        caption_text=caption_text,
        scheduled_for=scheduled_for,
        published_at=published_at,
        external_post_id=external_post_id,
        external_url=external_url,
        attempt_count=attempt_count,
        last_error=last_error,
    )
    job.save()
    return job

