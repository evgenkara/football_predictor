import math
import re
from pathlib import PurePosixPath

from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q


CONTENT_PAYLOAD_VERSION = "content.v1"
_SHA256_HEX = re.compile(r"[0-9a-f]{64}\Z", re.IGNORECASE)


def validate_sha256(value):
    if value and not _SHA256_HEX.fullmatch(value):
        raise ValidationError("Artifact hash must be a 64-character SHA-256 hex digest.")


def validate_relative_artifact_path(value):
    if not value:
        return
    path = PurePosixPath(value)
    if (
        value.startswith(("/", "~", "\\"))
        or "\\" in value
        or ":" in value
        or path.is_absolute()
        or ".." in path.parts
        or "." in path.parts
    ):
        raise ValidationError("Artifact path must be a normalized relative logical path.")


class ContentItem(models.Model):
    """A durable content artifact definition, separate from renderer output."""

    class ContentType(models.TextChoices):
        MATCH_PREVIEW = "match_preview", "Match preview"
        PREDICTION_OF_DAY = "prediction_of_day", "Prediction of the day"
        POST_MATCH_RECAP = "post_match_recap", "Post-match recap"
        STAT_BATTLE = "stat_battle", "Stat battle"
        WEEKEND_RADAR = "weekend_radar", "Weekend radar"
        ROUND_IN_60 = "round_in_60", "Round in 60"
        DAILY_TOP_MATCHES = "daily_top_matches", "Daily top matches"
        DATA_STORY = "data_story", "Data story"

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        READY = "ready", "Ready"
        RENDERING = "rendering", "Rendering"
        RENDERED = "rendered", "Rendered"
        APPROVED = "approved", "Approved"
        QUEUED = "queued", "Queued"
        PUBLISHED = "published", "Published"
        FAILED = "failed", "Failed"
        ARCHIVED = "archived", "Archived"

    _PROVENANCE_LOCKED_STATUSES = {
        Status.RENDERING,
        Status.RENDERED,
        Status.APPROVED,
        Status.QUEUED,
        Status.PUBLISHED,
        Status.ARCHIVED,
    }

    content_key = models.CharField(max_length=255, unique=True)
    content_type = models.CharField(max_length=32, choices=ContentType.choices)
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.DRAFT,
    )
    language = models.CharField(max_length=16, default="en")
    primary_match = models.ForeignKey(
        "football.Match",
        on_delete=models.PROTECT,
        related_name="content_items",
        null=True,
        blank=True,
    )
    prediction_snapshot = models.ForeignKey(
        "predictions.PredictionSnapshot",
        on_delete=models.PROTECT,
        related_name="content_items",
        null=True,
        blank=True,
    )
    title = models.CharField(max_length=255, blank=True, default="")
    hook = models.TextField(blank=True, default="")
    script_text = models.TextField(blank=True, default="")
    structured_payload = models.JSONField(default=dict, blank=True)
    payload_version = models.CharField(max_length=32, default=CONTENT_PAYLOAD_VERSION)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(fields=["status", "-created_at"]),
            models.Index(fields=["content_type", "-created_at"]),
        ]

    def clean(self):
        super().clean()
        errors = {}
        if not isinstance(self.structured_payload, dict):
            errors["structured_payload"] = "Structured payload must be a JSON object."
        if (
            self.primary_match_id
            and self.prediction_snapshot_id
            and self.prediction_snapshot.match_id != self.primary_match_id
        ):
            errors["prediction_snapshot"] = (
                "Prediction snapshot must belong to the primary match."
            )

        if self.pk:
            stored = ContentItem.objects.filter(pk=self.pk).only(
                "primary_match_id",
                "prediction_snapshot_id",
                "status",
            ).first()
            provenance_changed = stored and (
                stored.primary_match_id != self.primary_match_id
                or stored.prediction_snapshot_id != self.prediction_snapshot_id
            )
            if provenance_changed and (
                stored.status in self._PROVENANCE_LOCKED_STATUSES
                or ContentRender.objects.filter(content_item_id=self.pk).exists()
                or GraphicRender.objects.filter(content_item_id=self.pk).exists()
                or CarouselRender.objects.filter(content_item_id=self.pk).exists()
            ):
                errors["prediction_snapshot"] = (
                    "Source provenance cannot change after rendering has begun."
                )

        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.content_key} | {self.content_type} | {self.status}"


class ContentMatchProvenance(models.Model):
    """One explicitly ordered canonical match source for a content item."""

    content_item = models.ForeignKey(
        ContentItem,
        on_delete=models.PROTECT,
        related_name="match_provenance",
    )
    match = models.ForeignKey(
        "football.Match",
        on_delete=models.PROTECT,
        related_name="content_match_provenance",
    )
    position = models.PositiveIntegerField(validators=[MinValueValidator(0)])
    prediction_snapshot = models.ForeignKey(
        "predictions.PredictionSnapshot",
        on_delete=models.PROTECT,
        related_name="content_match_provenance",
        null=True,
        blank=True,
    )

    class Meta:
        ordering = ["position", "id"]
        constraints = [
            models.CheckConstraint(
                condition=Q(position__gte=0),
                name="content_match_provenance_position_nonnegative",
            ),
            models.UniqueConstraint(
                fields=["content_item", "position"],
                name="content_match_provenance_position_unique",
            ),
            models.UniqueConstraint(
                fields=["content_item", "match"],
                name="content_match_provenance_match_unique",
            ),
        ]

    def _content_provenance_is_locked(self, content_item_id=None):
        selected_id = content_item_id or self.content_item_id
        content_item = ContentItem.objects.filter(pk=selected_id).first()
        return content_item is not None and (
            content_item.status in ContentItem._PROVENANCE_LOCKED_STATUSES
            or ContentRender.objects.filter(content_item_id=selected_id).exists()
            or GraphicRender.objects.filter(content_item_id=selected_id).exists()
            or CarouselRender.objects.filter(content_item_id=selected_id).exists()
        )

    def clean(self):
        super().clean()
        errors = {}
        if (
            self.match_id
            and self.prediction_snapshot_id
            and self.prediction_snapshot.match_id != self.match_id
        ):
            errors["prediction_snapshot"] = (
                "Prediction snapshot must belong to the provenance match."
            )

        stored = None
        if not self._state.adding:
            stored = ContentMatchProvenance.objects.filter(pk=self.pk).only(
                "content_item_id",
                "match_id",
                "position",
                "prediction_snapshot_id",
            ).first()
        provenance_locked = self.content_item_id and (
            self._content_provenance_is_locked()
            or (
                stored is not None
                and self._content_provenance_is_locked(stored.content_item_id)
            )
        )
        if provenance_locked:
            if self._state.adding:
                errors["content_item"] = (
                    "Match provenance cannot be attached after rendering has begun."
                )
            else:
                if stored and (
                    stored.content_item_id != self.content_item_id
                    or stored.match_id != self.match_id
                    or stored.position != self.position
                    or stored.prediction_snapshot_id != self.prediction_snapshot_id
                ):
                    errors["content_item"] = (
                        "Match provenance cannot change after rendering has begun."
                    )

        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        if self._content_provenance_is_locked():
            raise ValidationError(
                "Match provenance cannot be deleted after rendering has begun."
            )
        return super().delete(*args, **kwargs)

    def __str__(self):
        return f"{self.content_item_id} | {self.position} | match {self.match_id}"


class ContentRender(models.Model):
    """One renderer attempt or output for a content item."""

    class RenderType(models.TextChoices):
        VERTICAL_VIDEO = "vertical_video", "Vertical video"

    class Status(models.TextChoices):
        QUEUED = "queued", "Queued"
        RENDERING = "rendering", "Rendering"
        SUCCEEDED = "succeeded", "Succeeded"
        FAILED = "failed", "Failed"
        CANCELLED = "cancelled", "Cancelled"

    render_key = models.CharField(max_length=255, unique=True)
    content_item = models.ForeignKey(
        ContentItem,
        on_delete=models.PROTECT,
        related_name="renders",
    )
    render_type = models.CharField(
        max_length=32,
        choices=RenderType.choices,
        default=RenderType.VERTICAL_VIDEO,
    )
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.QUEUED,
    )
    renderer_name = models.CharField(max_length=64, blank=True, default="")
    renderer_version = models.CharField(max_length=64, blank=True, default="")
    width = models.PositiveIntegerField(null=True, blank=True)
    height = models.PositiveIntegerField(null=True, blank=True)
    fps = models.FloatField(null=True, blank=True)
    duration_ms = models.PositiveBigIntegerField(null=True, blank=True)
    artifact_path = models.CharField(
        max_length=500,
        blank=True,
        default="",
        validators=[validate_relative_artifact_path],
    )
    artifact_sha256 = models.CharField(
        max_length=64,
        blank=True,
        default="",
        validators=[validate_sha256],
    )
    error_message = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(fields=["content_item", "status"]),
            models.Index(fields=["status", "-created_at"]),
        ]

    def clean(self):
        super().clean()
        errors = {}
        if self.fps is not None and (
            isinstance(self.fps, bool) or not math.isfinite(self.fps) or self.fps <= 0
        ):
            errors["fps"] = "FPS must be a finite positive number."
        if self.started_at and self.finished_at and self.finished_at < self.started_at:
            errors["finished_at"] = "Finish time cannot be before start time."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.render_key} | {self.render_type} | {self.status}"


class GraphicRender(models.Model):
    """One deterministic static graphic artifact for a content item."""

    class Surface(models.TextChoices):
        POST = "post", "Post"
        STORY = "story", "Story"

    class Format(models.TextChoices):
        PNG = "png", "PNG"

    render_key = models.CharField(max_length=255, unique=True)
    content_item = models.ForeignKey(
        ContentItem,
        on_delete=models.PROTECT,
        related_name="graphic_renders",
    )
    surface = models.CharField(max_length=16, choices=Surface.choices)
    artifact_path = models.CharField(
        max_length=500,
        validators=[validate_relative_artifact_path],
    )
    width = models.PositiveIntegerField()
    height = models.PositiveIntegerField()
    format = models.CharField(
        max_length=16,
        choices=Format.choices,
        default=Format.PNG,
    )
    sha256 = models.CharField(max_length=64, validators=[validate_sha256])
    file_size_bytes = models.PositiveBigIntegerField()
    renderer_name = models.CharField(max_length=64)
    renderer_version = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["content_item", "surface"])]

    def clean(self):
        super().clean()
        errors = {}
        dimensions = {
            self.Surface.POST: (1080, 1350),
            self.Surface.STORY: (1080, 1920),
        }
        expected = dimensions.get(self.surface)
        if expected is not None and (self.width, self.height) != expected:
            errors["width"] = (
                f"{self.get_surface_display()} graphics must be "
                f"{expected[0]}x{expected[1]}."
            )
        if self.format == self.Format.PNG and not self.artifact_path.endswith(".png"):
            errors["artifact_path"] = "PNG graphic artifacts must use a .png path."
        path = PurePosixPath(self.artifact_path) if self.artifact_path else None
        if path and path.parts[:3] != ("artifacts", "content", "graphics"):
            errors["artifact_path"] = (
                "Graphic artifacts must stay under artifacts/content/graphics/."
            )
        if self.sha256 and self.sha256 != self.sha256.lower():
            errors["sha256"] = "Artifact hash must use lowercase hexadecimal."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.render_key} | {self.surface} | {self.format}"


class CarouselRender(models.Model):
    """One deterministic ordered static carousel and its manifest."""

    class CarouselFormat(models.TextChoices):
        WEEKEND_RADAR = "weekend_radar", "Weekend Radar"
        ROUND_IN_60 = "round_in_60", "Round Results"

    render_key = models.CharField(max_length=255, unique=True)
    content_item = models.ForeignKey(
        ContentItem,
        on_delete=models.PROTECT,
        related_name="carousel_renders",
    )
    carousel_format = models.CharField(max_length=32, choices=CarouselFormat.choices)
    slide_count = models.PositiveIntegerField()
    manifest_path = models.CharField(
        max_length=500,
        validators=[validate_relative_artifact_path],
    )
    manifest_sha256 = models.CharField(max_length=64, validators=[validate_sha256])
    manifest_file_size_bytes = models.PositiveBigIntegerField()
    renderer_name = models.CharField(max_length=64)
    renderer_version = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["content_item", "carousel_format"])]

    def clean(self):
        super().clean()
        errors = {}
        if (
            self.carousel_format == self.CarouselFormat.WEEKEND_RADAR
            and self.content_item_id
            and not ContentItem.objects.filter(
                pk=self.content_item_id,
                content_type=ContentItem.ContentType.WEEKEND_RADAR,
            ).exists()
        ):
            errors["content_item"] = (
                "Weekend Radar carousel renders require Weekend Radar content."
            )
        if self.carousel_format == self.CarouselFormat.WEEKEND_RADAR and not (
            5 <= self.slide_count <= 7
        ):
            errors["slide_count"] = (
                "Weekend Radar carousels must contain five to seven slides."
            )
        if (
            self.carousel_format == self.CarouselFormat.ROUND_IN_60
            and self.content_item_id
            and not ContentItem.objects.filter(
                pk=self.content_item_id,
                content_type=ContentItem.ContentType.ROUND_IN_60,
            ).exists()
        ):
            errors["content_item"] = (
                "Round Results carousel renders require Round in 60 content."
            )
        if self.carousel_format == self.CarouselFormat.ROUND_IN_60 and not (
            5 <= self.slide_count <= 12
        ):
            errors["slide_count"] = (
                "Round Results carousels must contain five to twelve slides."
            )
        path = PurePosixPath(self.manifest_path) if self.manifest_path else None
        if path and (
            path.parts[:3] != ("artifacts", "content", "graphics")
            or path.name != "manifest.json"
        ):
            errors["manifest_path"] = (
                "Carousel manifests must be named manifest.json below "
                "artifacts/content/graphics/."
            )
        if self.manifest_sha256 and self.manifest_sha256 != self.manifest_sha256.lower():
            errors["manifest_sha256"] = "Manifest hash must use lowercase hexadecimal."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.render_key} | {self.carousel_format} | {self.slide_count} slides"


class CarouselSlideRender(models.Model):
    """One ordered PNG member of a deterministic static carousel."""

    class Role(models.TextChoices):
        COVER = "cover", "Cover"
        SUMMARY = "summary", "Summary"
        RESULT_BOARD = "result_board", "Result board"
        HIGHLIGHTS = "highlights", "Highlights"
        MATCH = "match", "Ranked match"
        TOP_FIXTURE = "top_fixture", "Top fixture"
        CTA = "cta", "CTA"

    class Format(models.TextChoices):
        PNG = "png", "PNG"

    carousel_render = models.ForeignKey(
        CarouselRender,
        on_delete=models.CASCADE,
        related_name="slides",
    )
    position = models.PositiveIntegerField(validators=[MinValueValidator(0)])
    role = models.CharField(max_length=16, choices=Role.choices)
    match = models.ForeignKey(
        "football.Match",
        on_delete=models.PROTECT,
        related_name="carousel_slide_renders",
        null=True,
        blank=True,
    )
    rank = models.PositiveIntegerField(
        validators=[MinValueValidator(1), MaxValueValidator(5)],
        null=True,
        blank=True,
    )
    artifact_path = models.CharField(
        max_length=500,
        validators=[validate_relative_artifact_path],
    )
    width = models.PositiveIntegerField()
    height = models.PositiveIntegerField()
    format = models.CharField(
        max_length=16,
        choices=Format.choices,
        default=Format.PNG,
    )
    sha256 = models.CharField(max_length=64, validators=[validate_sha256])
    file_size_bytes = models.PositiveBigIntegerField()

    class Meta:
        ordering = ["position", "id"]
        constraints = [
            models.CheckConstraint(
                condition=Q(position__gte=0),
                name="carousel_slide_position_nonnegative",
            ),
            models.UniqueConstraint(
                fields=["carousel_render", "position"],
                name="carousel_slide_position_unique",
            ),
        ]

    def clean(self):
        super().clean()
        errors = {}
        if (self.width, self.height) != (1080, 1350):
            errors["width"] = "Carousel slides must be 1080x1350."
        if self.format == self.Format.PNG and not self.artifact_path.endswith(".png"):
            errors["artifact_path"] = "Carousel PNG artifacts must use a .png path."
        path = PurePosixPath(self.artifact_path) if self.artifact_path else None
        if path and path.parts[:3] != ("artifacts", "content", "graphics"):
            errors["artifact_path"] = (
                "Carousel artifacts must stay under artifacts/content/graphics/."
            )
        if self.sha256 and self.sha256 != self.sha256.lower():
            errors["sha256"] = "Artifact hash must use lowercase hexadecimal."
        match_role = self.role in {self.Role.MATCH, self.Role.TOP_FIXTURE}
        if match_role != (self.match_id is not None and self.rank is not None):
            errors["role"] = (
                "Only ranked match slides may reference a Match and rank."
            )
        if self.role == self.Role.TOP_FIXTURE and self.rank != 1:
            errors["rank"] = "Top fixture slides must use rank #1."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.carousel_render_id} | {self.position} | {self.role}"


class CarouselSlideMatchProvenance(models.Model):
    """One ordered canonical Match visibly represented on a carousel slide."""

    slide = models.ForeignKey(
        CarouselSlideRender,
        on_delete=models.CASCADE,
        related_name="match_provenance",
    )
    match = models.ForeignKey(
        "football.Match",
        on_delete=models.PROTECT,
        related_name="carousel_slide_match_provenance",
    )
    position = models.PositiveIntegerField(validators=[MinValueValidator(0)])

    class Meta:
        ordering = ["position", "id"]
        constraints = [
            models.CheckConstraint(
                condition=Q(position__gte=0),
                name="carousel_slide_match_position_nonnegative",
            ),
            models.UniqueConstraint(
                fields=["slide", "position"],
                name="carousel_slide_match_position_unique",
            ),
            models.UniqueConstraint(
                fields=["slide", "match"],
                name="carousel_slide_match_unique",
            ),
        ]

    def __str__(self):
        return f"slide {self.slide_id} | {self.position} | match {self.match_id}"


class TeamCrestAsset(models.Model):
    """One approved local crest candidate for one canonical football team."""

    class Status(models.TextChoices):
        READY = "ready", "Ready"
        INVALID = "invalid", "Invalid"
        UNAVAILABLE = "unavailable", "Unavailable"
        ARCHIVED = "archived", "Archived"

    team = models.OneToOneField(
        "football.Team",
        on_delete=models.PROTECT,
        related_name="content_crest_asset",
    )
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.UNAVAILABLE,
        db_index=True,
    )
    artifact_path = models.CharField(
        max_length=500,
        validators=[validate_relative_artifact_path],
    )
    artifact_sha256 = models.CharField(max_length=64, validators=[validate_sha256])
    mime_type = models.CharField(max_length=64, default="image/png")
    width = models.PositiveIntegerField(
        validators=[MinValueValidator(1), MaxValueValidator(512)]
    )
    height = models.PositiveIntegerField(
        validators=[MinValueValidator(1), MaxValueValidator(512)]
    )
    source_name = models.CharField(max_length=255)
    source_reference = models.CharField(max_length=500, blank=True, default="")
    usage_approved = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["team_id"]

    def clean(self):
        super().clean()
        errors = {}
        if self.artifact_sha256 and self.artifact_sha256 != self.artifact_sha256.lower():
            errors["artifact_sha256"] = "Artifact hash must use lowercase hexadecimal."
        if self.mime_type != "image/png":
            errors["mime_type"] = "Normalized team crests must use image/png."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)

    def __str__(self):
        return f"Team {self.team_id} crest | {self.status}"


class PublicationJob(models.Model):
    """A persisted intent or attempt to publish one successful render."""

    class Platform(models.TextChoices):
        YOUTUBE_SHORTS = "youtube_shorts", "YouTube Shorts"
        INSTAGRAM_REELS = "instagram_reels", "Instagram Reels"
        TIKTOK = "tiktok", "TikTok"
        FACEBOOK_REELS = "facebook_reels", "Facebook Reels"

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        QUEUED = "queued", "Queued"
        PUBLISHING = "publishing", "Publishing"
        PUBLISHED = "published", "Published"
        FAILED = "failed", "Failed"
        CANCELLED = "cancelled", "Cancelled"

    publication_key = models.CharField(max_length=255, unique=True)
    render = models.ForeignKey(
        ContentRender,
        on_delete=models.PROTECT,
        related_name="publication_jobs",
    )
    platform = models.CharField(max_length=32, choices=Platform.choices)
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.DRAFT,
    )
    caption_text = models.TextField(blank=True, default="")
    scheduled_for = models.DateTimeField(null=True, blank=True)
    published_at = models.DateTimeField(null=True, blank=True)
    external_post_id = models.CharField(max_length=255, blank=True, default="")
    external_url = models.URLField(max_length=500, blank=True, default="")
    attempt_count = models.PositiveIntegerField(
        default=0,
        validators=[MinValueValidator(0)],
    )
    last_error = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.CheckConstraint(
                condition=Q(attempt_count__gte=0),
                name="content_publication_attempt_nonnegative",
            )
        ]
        indexes = [
            models.Index(fields=["status", "scheduled_for"]),
            models.Index(fields=["platform", "status"]),
        ]

    def clean(self):
        super().clean()
        errors = {}
        if self.render_id and self.render.status != ContentRender.Status.SUCCEEDED:
            errors["render"] = "Publication jobs require a successful render."
        if self.status == self.Status.PUBLISHED and self.published_at is None:
            errors["published_at"] = "Published jobs require a publication timestamp."
        elif self.status != self.Status.PUBLISHED and self.published_at is not None:
            errors["published_at"] = (
                "Publication timestamp is only valid for published jobs."
            )
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.publication_key} | {self.platform} | {self.status}"
