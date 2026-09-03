import content_engine.models
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("content_engine", "0005_alter_contentitem_content_type"),
    ]

    operations = [
        migrations.CreateModel(
            name="GraphicRender",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("render_key", models.CharField(max_length=255, unique=True)),
                (
                    "surface",
                    models.CharField(
                        choices=[("post", "Post"), ("story", "Story")],
                        max_length=16,
                    ),
                ),
                (
                    "artifact_path",
                    models.CharField(
                        max_length=500,
                        validators=[
                            content_engine.models.validate_relative_artifact_path
                        ],
                    ),
                ),
                ("width", models.PositiveIntegerField()),
                ("height", models.PositiveIntegerField()),
                (
                    "format",
                    models.CharField(
                        choices=[("png", "PNG")], default="png", max_length=16
                    ),
                ),
                (
                    "sha256",
                    models.CharField(
                        max_length=64,
                        validators=[content_engine.models.validate_sha256],
                    ),
                ),
                ("file_size_bytes", models.PositiveBigIntegerField()),
                ("renderer_name", models.CharField(max_length=64)),
                ("renderer_version", models.CharField(max_length=64)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                (
                    "content_item",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="graphic_renders",
                        to="content_engine.contentitem",
                    ),
                ),
            ],
            options={
                "ordering": ["-created_at", "-id"],
                "indexes": [
                    models.Index(
                        fields=["content_item", "surface"],
                        name="content_eng_content_5cf6aa_idx",
                    )
                ],
            },
        ),
    ]
