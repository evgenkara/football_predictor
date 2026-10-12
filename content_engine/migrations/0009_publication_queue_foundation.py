import hashlib
import json

import content_engine.models
import django.db.models.deletion
from django.db import migrations, models


PLATFORM_MAPPING = {
    "youtube_shorts": ("youtube", "short"),
    "instagram_reels": ("instagram", "reel"),
    "tiktok": ("tiktok", "video"),
    "facebook_reels": ("facebook", "reel"),
}


def backfill_publication_contract(apps, schema_editor):
    PublicationJob = apps.get_model("content_engine", "PublicationJob")
    for job in PublicationJob.objects.select_related("render").all().iterator():
        destination, placement = PLATFORM_MAPPING[job.platform]
        render = job.render
        contract = {
            "artifact_id": render.pk,
            "artifact_path": render.artifact_path,
            "artifact_sha256": render.artifact_sha256,
            "content_item_id": render.content_item_id,
            "duration_ms": render.duration_ms,
            "fps": render.fps,
            "height": render.height,
            "media_kind": "video",
            "render_type": render.render_type,
            "renderer_name": render.renderer_name,
            "renderer_version": render.renderer_version,
            "width": render.width,
        }
        encoded = json.dumps(contract, sort_keys=True, separators=(",", ":"))
        job.destination = destination
        job.placement = placement
        job.media_kind = "video"
        job.artifact_fingerprint = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
        if job.status in {"queued", "publishing", "failed"}:
            job.status = "ready_for_review"
        elif job.status == "published":
            job.approved_at = job.updated_at
        job.save(
            update_fields=[
                "destination",
                "placement",
                "media_kind",
                "artifact_fingerprint",
                "status",
                "approved_at",
            ]
        )


def reverse_publication_statuses(apps, schema_editor):
    PublicationJob = apps.get_model("content_engine", "PublicationJob")
    PublicationJob.objects.filter(status="scheduled").update(status="queued")
    PublicationJob.objects.filter(status__in=["ready_for_review", "approved"]).update(
        status="draft"
    )


class Migration(migrations.Migration):

    dependencies = [("content_engine", "0008_round_results_carousel_provenance")]

    operations = [
        migrations.AddField(
            model_name="publicationjob",
            name="approved_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="publicationjob",
            name="artifact_fingerprint",
            field=models.CharField(
                default="",
                max_length=64,
                validators=[content_engine.models.validate_sha256],
            ),
            preserve_default=False,
        ),
        migrations.AddField(
            model_name="publicationjob",
            name="carousel_render",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="publication_jobs",
                to="content_engine.carouselrender",
            ),
        ),
        migrations.AddField(
            model_name="publicationjob",
            name="destination",
            field=models.CharField(
                choices=[
                    ("facebook", "Facebook"),
                    ("instagram", "Instagram"),
                    ("tiktok", "TikTok"),
                    ("youtube", "YouTube"),
                ],
                default="",
                max_length=16,
            ),
            preserve_default=False,
        ),
        migrations.AddField(
            model_name="publicationjob",
            name="graphic_render",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="publication_jobs",
                to="content_engine.graphicrender",
            ),
        ),
        migrations.AddField(
            model_name="publicationjob",
            name="media_kind",
            field=models.CharField(
                choices=[
                    ("video", "Video"),
                    ("single_image", "Single image"),
                    ("carousel", "Carousel"),
                ],
                default="",
                max_length=16,
            ),
            preserve_default=False,
        ),
        migrations.AddField(
            model_name="publicationjob",
            name="placement",
            field=models.CharField(
                choices=[
                    ("feed", "Feed"),
                    ("reel", "Reel"),
                    ("carousel", "Carousel"),
                    ("video", "Video"),
                    ("short", "Short"),
                ],
                default="",
                max_length=16,
            ),
            preserve_default=False,
        ),
        migrations.AlterField(
            model_name="publicationjob",
            name="platform",
            field=models.CharField(
                blank=True,
                choices=[
                    ("youtube_shorts", "YouTube Shorts"),
                    ("instagram_reels", "Instagram Reels"),
                    ("tiktok", "TikTok"),
                    ("facebook_reels", "Facebook Reels"),
                ],
                default="",
                max_length=32,
            ),
        ),
        migrations.AlterField(
            model_name="publicationjob",
            name="render",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="publication_jobs",
                to="content_engine.contentrender",
            ),
        ),
        migrations.AlterField(
            model_name="publicationjob",
            name="status",
            field=models.CharField(
                choices=[
                    ("draft", "Draft"),
                    ("ready_for_review", "Ready for review"),
                    ("approved", "Approved"),
                    ("scheduled", "Scheduled"),
                    ("publishing", "Publishing"),
                    ("published", "Published"),
                    ("failed", "Failed"),
                    ("cancelled", "Cancelled"),
                ],
                default="draft",
                max_length=20,
            ),
        ),
        migrations.RunPython(backfill_publication_contract, reverse_publication_statuses),
        migrations.RemoveIndex(
            model_name="publicationjob",
            name="content_eng_platfor_7f0c8a_idx",
        ),
        migrations.AddIndex(
            model_name="publicationjob",
            index=models.Index(
                fields=["destination", "status"],
                name="content_pub_dest_status_idx",
            ),
        ),
        migrations.AddConstraint(
            model_name="publicationjob",
            constraint=models.CheckConstraint(
                condition=(
                    models.Q(
                        render__isnull=False,
                        graphic_render__isnull=True,
                        carousel_render__isnull=True,
                    )
                    | models.Q(
                        render__isnull=True,
                        graphic_render__isnull=False,
                        carousel_render__isnull=True,
                    )
                    | models.Q(
                        render__isnull=True,
                        graphic_render__isnull=True,
                        carousel_render__isnull=False,
                    )
                ),
                name="content_publication_exactly_one_artifact",
            ),
        ),
        migrations.AddConstraint(
            model_name="publicationjob",
            constraint=models.UniqueConstraint(
                condition=models.Q(render__isnull=False, platform=""),
                fields=("render", "destination", "placement"),
                name="content_publication_video_destination_unique",
            ),
        ),
        migrations.AddConstraint(
            model_name="publicationjob",
            constraint=models.UniqueConstraint(
                condition=models.Q(graphic_render__isnull=False, platform=""),
                fields=("graphic_render", "destination", "placement"),
                name="content_publication_graphic_destination_unique",
            ),
        ),
        migrations.AddConstraint(
            model_name="publicationjob",
            constraint=models.UniqueConstraint(
                condition=models.Q(carousel_render__isnull=False, platform=""),
                fields=("carousel_render", "destination", "placement"),
                name="content_publication_carousel_destination_unique",
            ),
        ),
    ]
