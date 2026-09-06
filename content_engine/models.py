import math
import re
from pathlib import PurePosixPath
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q
from django.utils import timezone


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
    """One governed publication intent pinned to exactly one persisted artifact."""

    class Platform(models.TextChoices):
        """Legacy FC-001 combined platform values; not the CP-001 contract."""

        YOUTUBE_SHORTS = "youtube_shorts", "YouTube Shorts"
        INSTAGRAM_REELS = "instagram_reels", "Instagram Reels"
        TIKTOK = "tiktok", "TikTok"
        FACEBOOK_REELS = "facebook_reels", "Facebook Reels"

    class Destination(models.TextChoices):
        FACEBOOK = "facebook", "Facebook"
        INSTAGRAM = "instagram", "Instagram"
        TIKTOK = "tiktok", "TikTok"
        YOUTUBE = "youtube", "YouTube"

    class Visibility(models.TextChoices):
        PRIVATE = "private", "Private"
        UNLISTED = "unlisted", "Unlisted"
        PUBLIC = "public", "Public"

    class Placement(models.TextChoices):
        FEED = "feed", "Feed"
        REEL = "reel", "Reel"
        CAROUSEL = "carousel", "Carousel"
        VIDEO = "video", "Video"
        SHORT = "short", "Short"

    class MediaKind(models.TextChoices):
        VIDEO = "video", "Video"
        SINGLE_IMAGE = "single_image", "Single image"
        CAROUSEL = "carousel", "Carousel"

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        READY_FOR_REVIEW = "ready_for_review", "Ready for review"
        APPROVED = "approved", "Approved"
        SCHEDULED = "scheduled", "Scheduled"
        PUBLISHING = "publishing", "Publishing"
        RETRY_WAIT = "retry_wait", "Retry wait"
        PUBLISHED = "published", "Published"
        FAILED = "failed", "Failed"
        CANCELLED = "cancelled", "Cancelled"

    IDENTITY_LOCKED_STATUSES = {
        Status.APPROVED,
        Status.SCHEDULED,
        Status.PUBLISHING,
        Status.RETRY_WAIT,
        Status.PUBLISHED,
        Status.FAILED,
        Status.CANCELLED,
    }
    APPROVED_STATUSES = {
        Status.APPROVED,
        Status.SCHEDULED,
        Status.PUBLISHING,
        Status.RETRY_WAIT,
        Status.PUBLISHED,
        Status.FAILED,
    }
    ALLOWED_TRANSITIONS = {
        Status.DRAFT: {Status.READY_FOR_REVIEW, Status.CANCELLED},
        Status.READY_FOR_REVIEW: {Status.APPROVED, Status.CANCELLED},
        Status.APPROVED: {Status.SCHEDULED, Status.CANCELLED},
        Status.SCHEDULED: {Status.PUBLISHING, Status.CANCELLED},
        Status.PUBLISHING: {Status.RETRY_WAIT, Status.PUBLISHED, Status.FAILED},
        Status.RETRY_WAIT: {Status.PUBLISHING},
        Status.FAILED: {Status.CANCELLED},
        Status.PUBLISHED: set(),
        Status.CANCELLED: set(),
    }

    publication_key = models.CharField(max_length=255, unique=True)
    render = models.ForeignKey(
        ContentRender,
        on_delete=models.PROTECT,
        related_name="publication_jobs",
        null=True,
        blank=True,
    )
    graphic_render = models.ForeignKey(
        GraphicRender,
        on_delete=models.PROTECT,
        related_name="publication_jobs",
        null=True,
        blank=True,
    )
    carousel_render = models.ForeignKey(
        CarouselRender,
        on_delete=models.PROTECT,
        related_name="publication_jobs",
        null=True,
        blank=True,
    )
    platform = models.CharField(
        max_length=32,
        choices=Platform.choices,
        blank=True,
        default="",
    )
    destination = models.CharField(max_length=16, choices=Destination.choices)
    placement = models.CharField(max_length=16, choices=Placement.choices)
    media_kind = models.CharField(max_length=16, choices=MediaKind.choices)
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.DRAFT,
    )
    title_text = models.CharField(max_length=100, blank=True, default="")
    visibility = models.CharField(max_length=8, choices=Visibility.choices, blank=True, default="")
    caption_text = models.TextField(blank=True, default="")
    artifact_fingerprint = models.CharField(
        max_length=64,
        validators=[validate_sha256],
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    scheduled_for = models.DateTimeField(null=True, blank=True)
    published_at = models.DateTimeField(null=True, blank=True)
    external_post_id = models.CharField(max_length=255, blank=True, default="")
    external_url = models.URLField(max_length=500, blank=True, default="")
    attempt_count = models.PositiveIntegerField(
        default=0,
        validators=[MinValueValidator(0)],
    )
    last_error = models.TextField(blank=True, default="")
    next_attempt_at = models.DateTimeField(null=True, blank=True)
    delivery_claim_token = models.UUIDField(null=True, blank=True, editable=False)
    delivery_claimed_at = models.DateTimeField(null=True, blank=True, editable=False)
    delivery_lease_until = models.DateTimeField(null=True, blank=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.CheckConstraint(
                condition=Q(attempt_count__gte=0),
                name="content_publication_attempt_nonnegative",
            ),
            models.CheckConstraint(
                condition=(
                    Q(
                        render__isnull=False,
                        graphic_render__isnull=True,
                        carousel_render__isnull=True,
                    )
                    | Q(
                        render__isnull=True,
                        graphic_render__isnull=False,
                        carousel_render__isnull=True,
                    )
                    | Q(
                        render__isnull=True,
                        graphic_render__isnull=True,
                        carousel_render__isnull=False,
                    )
                ),
                name="content_publication_exactly_one_artifact",
            ),
            models.UniqueConstraint(
                fields=["render", "destination", "placement"],
                condition=Q(render__isnull=False, platform=""),
                name="content_publication_video_destination_unique",
            ),
            models.UniqueConstraint(
                fields=["graphic_render", "destination", "placement"],
                condition=Q(graphic_render__isnull=False, platform=""),
                name="content_publication_graphic_destination_unique",
            ),
            models.UniqueConstraint(
                fields=["carousel_render", "destination", "placement"],
                condition=Q(carousel_render__isnull=False, platform=""),
                name="content_publication_carousel_destination_unique",
            ),
        ]
        indexes = [
            models.Index(fields=["status", "scheduled_for"]),
            models.Index(
                fields=["status", "next_attempt_at"],
                name="content_pub_status_retry_idx",
            ),
            models.Index(
                fields=["destination", "status"],
                name="content_pub_dest_status_idx",
            ),
        ]

    @property
    def content_item_id(self):
        if self.render_id:
            return self.render.content_item_id
        if self.graphic_render_id:
            return self.graphic_render.content_item_id
        if self.carousel_render_id:
            return self.carousel_render.content_item_id
        return None

    @property
    def idempotency_key(self):
        return self.publication_key

    def clean(self):
        super().clean()
        errors = {}
        artifacts = (
            (self.render_id, self.MediaKind.VIDEO, "render"),
            (self.graphic_render_id, self.MediaKind.SINGLE_IMAGE, "graphic_render"),
            (self.carousel_render_id, self.MediaKind.CAROUSEL, "carousel_render"),
        )
        selected = [entry for entry in artifacts if entry[0] is not None]
        if len(selected) != 1:
            errors["media_kind"] = "Publication jobs require exactly one artifact."
        elif self.media_kind != selected[0][1]:
            errors["media_kind"] = "Media kind must match the pinned artifact family."
        if self.render_id and self.render.status != ContentRender.Status.SUCCEEDED:
            errors["render"] = "Video publication jobs require a successful render."

        supported = {
            (self.Destination.INSTAGRAM, self.Placement.FEED): self.MediaKind.SINGLE_IMAGE,
            (self.Destination.INSTAGRAM, self.Placement.CAROUSEL): self.MediaKind.CAROUSEL,
            (self.Destination.INSTAGRAM, self.Placement.REEL): self.MediaKind.VIDEO,
            (self.Destination.FACEBOOK, self.Placement.FEED): self.MediaKind.SINGLE_IMAGE,
            (self.Destination.FACEBOOK, self.Placement.REEL): self.MediaKind.VIDEO,
            (self.Destination.TIKTOK, self.Placement.VIDEO): self.MediaKind.VIDEO,
            (self.Destination.YOUTUBE, self.Placement.SHORT): self.MediaKind.VIDEO,
        }
        if self.destination == self.Destination.YOUTUBE:
            from content_engine.publication_metadata import valid_youtube_title
            if not valid_youtube_title(self.title_text):
                errors["title_text"] = "YouTube requires a valid title of at most 100 characters."
            if self.visibility not in self.Visibility.values:
                errors["visibility"] = "YouTube requires explicit publication visibility."
        elif self.visibility != "":
            errors["visibility"] = "This destination does not use governed visibility."

        expected_kind = supported.get((self.destination, self.placement))
        if expected_kind is None:
            errors["placement"] = "Placement is not supported for this destination."
        elif self.media_kind != expected_kind:
            errors["media_kind"] = "Media kind is incompatible with the destination placement."

        if (
            self.scheduled_for is not None
            and hasattr(self.scheduled_for, "utcoffset")
            and timezone.is_naive(self.scheduled_for)
        ):
            errors["scheduled_for"] = "Scheduled publication time must be timezone-aware."
        if self.status == self.Status.SCHEDULED and self.scheduled_for is None:
            errors["scheduled_for"] = "Scheduled jobs require a publication time."
        if self.status == self.Status.RETRY_WAIT and self.next_attempt_at is None:
            errors["next_attempt_at"] = "Retry-wait jobs require a next attempt time."
        elif self.status != self.Status.RETRY_WAIT and self.next_attempt_at is not None:
            errors["next_attempt_at"] = "Next attempt time is only valid for retry-wait jobs."
        for field_name in (
            "next_attempt_at",
            "delivery_claimed_at",
            "delivery_lease_until",
        ):
            value = getattr(self, field_name)
            if value is not None and timezone.is_naive(value):
                errors[field_name] = "Publication worker timestamps must be timezone-aware."
        claim_values = (
            self.delivery_claim_token,
            self.delivery_claimed_at,
            self.delivery_lease_until,
        )
        if self.status == self.Status.PUBLISHING and any(
            value is None for value in claim_values
        ):
            errors["delivery_claim_token"] = (
                "Publishing jobs require a complete delivery claim."
            )
        elif self.status != self.Status.PUBLISHING and any(
            value is not None for value in claim_values
        ):
            errors["delivery_claim_token"] = (
                "Delivery claims are only valid for publishing jobs."
            )
        if self.status in {self.Status.DRAFT, self.Status.READY_FOR_REVIEW}:
            if self.approved_at is not None:
                errors["approved_at"] = "Unapproved jobs cannot have an approval timestamp."
            if self.scheduled_for is not None:
                errors["scheduled_for"] = "Unapproved jobs cannot be scheduled."
        elif self.status in self.APPROVED_STATUSES and self.approved_at is None:
            errors["approved_at"] = "Approved publication state requires explicit approval."
        if self.status == self.Status.PUBLISHED and self.published_at is None:
            errors["published_at"] = "Published jobs require a publication timestamp."
        elif self.status != self.Status.PUBLISHED and self.published_at is not None:
            errors["published_at"] = (
                "Publication timestamp is only valid for published jobs."
            )

        stored = None
        if self.pk:
            stored = PublicationJob.objects.filter(pk=self.pk).first()
        if self._state.adding and self.status != self.Status.DRAFT:
            errors["status"] = "Publication jobs must be created as drafts."
        elif stored and stored.status != self.status:
            allowed = self.ALLOWED_TRANSITIONS.get(stored.status, set())
            if self.status not in allowed:
                errors["status"] = (
                    f"Invalid publication transition: {stored.status} -> {self.status}."
                )

        if stored and stored.status in self.IDENTITY_LOCKED_STATUSES:
            identity_fields = (
                "publication_key",
                "render_id",
                "graphic_render_id",
                "carousel_render_id",
                "destination",
                "placement",
                "media_kind",
                "caption_text",
                "title_text",
                "visibility",
                "artifact_fingerprint",
            )
            if any(getattr(stored, field) != getattr(self, field) for field in identity_fields):
                errors["status"] = "Approved publication identity is immutable."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.publication_key} | {self.destination}/{self.placement} | {self.status}"


class DeliveryAttempt(models.Model):
    """One durable, ordered execution attempt for a publication job."""

    class Status(models.TextChoices):
        STARTED = "started", "Started"
        SUCCEEDED = "succeeded", "Succeeded"
        RETRYABLE_FAILURE = "retryable_failure", "Retryable failure"
        PERMANENT_FAILURE = "permanent_failure", "Permanent failure"
        UNCERTAIN = "uncertain", "Uncertain"

    TERMINAL_STATUSES = {
        Status.SUCCEEDED,
        Status.RETRYABLE_FAILURE,
        Status.PERMANENT_FAILURE,
        Status.UNCERTAIN,
    }

    publication_job = models.ForeignKey(
        PublicationJob,
        on_delete=models.PROTECT,
        related_name="delivery_attempts",
    )
    attempt_number = models.PositiveIntegerField(validators=[MinValueValidator(1)])
    status = models.CharField(
        max_length=24,
        choices=Status.choices,
        default=Status.STARTED,
    )
    idempotency_key = models.CharField(max_length=255)
    destination = models.CharField(
        max_length=16,
        choices=PublicationJob.Destination.choices,
    )
    started_at = models.DateTimeField()
    finished_at = models.DateTimeField(null=True, blank=True)
    provider_status = models.CharField(max_length=255, blank=True, default="")
    external_publication_id = models.CharField(max_length=255, blank=True, default="")
    external_url = models.URLField(max_length=500, blank=True, default="")
    error_classification = models.CharField(max_length=64, blank=True, default="")
    error_message = models.TextField(blank=True, default="")
    retryable = models.BooleanField(default=False)
    next_retry_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["attempt_number"]
        constraints = [
            models.UniqueConstraint(
                fields=["publication_job", "attempt_number"],
                name="content_delivery_attempt_number_unique",
            ),
            models.CheckConstraint(
                condition=Q(attempt_number__gte=1),
                name="content_delivery_attempt_positive",
            ),
        ]
        indexes = [
            models.Index(
                fields=["status", "started_at"],
                name="content_da_status_start_idx",
            ),
        ]

    def clean(self):
        super().clean()
        errors = {}
        if self.publication_job_id:
            job = self.publication_job
            if self.idempotency_key != job.publication_key:
                errors["idempotency_key"] = (
                    "Delivery attempts must retain the publication idempotency key."
                )
            if self.destination != job.destination:
                errors["destination"] = (
                    "Delivery attempt destination must match its publication job."
                )
        for field_name in ("started_at", "finished_at", "next_retry_at"):
            value = getattr(self, field_name)
            if value is not None and timezone.is_naive(value):
                errors[field_name] = "Delivery attempt timestamps must be timezone-aware."

        if self.status == self.Status.STARTED:
            if self.finished_at is not None:
                errors["finished_at"] = "Started attempts cannot be finished."
            if self.retryable or self.next_retry_at is not None:
                errors["retryable"] = "Started attempts cannot be retryable."
            if any(
                (
                    self.provider_status,
                    self.external_publication_id,
                    self.external_url,
                    self.error_classification,
                    self.error_message,
                )
            ):
                errors["status"] = "Started attempts cannot contain terminal results."
        else:
            if self.finished_at is None:
                errors["finished_at"] = "Terminal attempts require a finish time."
            if self.status == self.Status.RETRYABLE_FAILURE:
                if not self.retryable or self.next_retry_at is None:
                    errors["retryable"] = (
                        "Retryable failures require a next retry time."
                    )
            elif self.retryable or self.next_retry_at is not None:
                errors["retryable"] = (
                    "Only retryable failures may schedule another attempt."
                )
            if self.status in {
                self.Status.RETRYABLE_FAILURE,
                self.Status.PERMANENT_FAILURE,
                self.Status.UNCERTAIN,
            } and not self.error_classification:
                errors["error_classification"] = (
                    "Failed attempts require an error classification."
                )
            if self.status == self.Status.SUCCEEDED and any(
                (self.error_classification, self.error_message)
            ):
                errors["error_classification"] = (
                    "Successful attempts cannot contain failure details."
                )

        stored = None
        if self.pk:
            stored = DeliveryAttempt.objects.filter(pk=self.pk).first()
        if self._state.adding and self.status != self.Status.STARTED:
            errors["status"] = "Delivery attempts must be created as started."
        elif stored:
            identity_fields = (
                "publication_job_id",
                "attempt_number",
                "idempotency_key",
                "destination",
                "started_at",
            )
            if any(
                getattr(stored, field) != getattr(self, field)
                for field in identity_fields
            ):
                errors["status"] = "Delivery attempt identity is immutable."
            if stored.status != self.status:
                if (
                    stored.status != self.Status.STARTED
                    or self.status not in self.TERMINAL_STATUSES
                ):
                    errors["status"] = (
                        f"Invalid delivery attempt transition: "
                        f"{stored.status} -> {self.status}."
                    )
            elif stored.status in self.TERMINAL_STATUSES:
                terminal_fields = (
                    "finished_at",
                    "provider_status",
                    "external_publication_id",
                    "external_url",
                    "error_classification",
                    "error_message",
                    "retryable",
                    "next_retry_at",
                )
                if any(
                    getattr(stored, field) != getattr(self, field)
                    for field in terminal_fields
                ):
                    errors["status"] = "Terminal delivery attempts are immutable."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)

    def __str__(self):
        return (
            f"{self.publication_job_id} attempt {self.attempt_number} | {self.status}"
        )


class DailyContentPlan(models.Model):
    """One deterministic editorial plan for a local calendar day."""

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        READY_FOR_REVIEW = "ready_for_review", "Ready for review"
        REVIEWED = "reviewed", "Reviewed"
        CANCELLED = "cancelled", "Cancelled"

    ALLOWED_TRANSITIONS = {
        Status.DRAFT: {Status.READY_FOR_REVIEW, Status.CANCELLED},
        Status.READY_FOR_REVIEW: {Status.REVIEWED},
        Status.REVIEWED: set(),
        Status.CANCELLED: set(),
    }

    plan_key = models.CharField(max_length=255, unique=True)
    planning_date = models.DateField()
    timezone = models.CharField(max_length=64)
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.DRAFT,
    )
    policy_version = models.CharField(max_length=32)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-planning_date", "timezone", "policy_version"]
        constraints = [
            models.UniqueConstraint(
                fields=["planning_date", "timezone", "policy_version"],
                name="content_daily_plan_identity_unique",
            ),
        ]
        indexes = [
            models.Index(
                fields=["planning_date", "status"],
                name="content_plan_date_status_idx",
            ),
        ]

    def clean(self):
        super().clean()
        errors = {}
        try:
            ZoneInfo(self.timezone)
        except (ZoneInfoNotFoundError, ValueError, TypeError):
            errors["timezone"] = "Plan timezone must be a valid IANA timezone."
        expected_key = (
            f"daily-content-plan:{self.planning_date.isoformat()}:"
            f"{self.timezone}:{self.policy_version}"
            if self.planning_date and self.timezone and self.policy_version
            else None
        )
        if expected_key and self.plan_key != expected_key:
            errors["plan_key"] = "Plan key must match its date, timezone, and policy."

        stored = None
        if self.pk:
            stored = DailyContentPlan.objects.filter(pk=self.pk).first()
        if self._state.adding and self.status != self.Status.DRAFT:
            errors["status"] = "Daily content plans must be created as drafts."
        elif stored and stored.status != self.status:
            allowed = self.ALLOWED_TRANSITIONS.get(stored.status, set())
            if self.status not in allowed:
                errors["status"] = (
                    f"Invalid daily plan transition: {stored.status} -> {self.status}."
                )
        if self.status == self.Status.REVIEWED and self.reviewed_at is None:
            errors["reviewed_at"] = "Reviewed daily plans require a review timestamp."
        elif self.status != self.Status.REVIEWED and self.reviewed_at is not None:
            errors["reviewed_at"] = (
                "A review timestamp is only valid for reviewed daily plans."
            )
        if (
            stored
            and stored.status == self.Status.REVIEWED
            and stored.reviewed_at != self.reviewed_at
        ):
            errors["reviewed_at"] = "The completed review timestamp is immutable."
        if stored and (
            stored.plan_key != self.plan_key
            or stored.planning_date != self.planning_date
            or stored.timezone != self.timezone
            or stored.policy_version != self.policy_version
        ):
            errors["plan_key"] = "Daily plan identity is immutable."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.plan_key} | {self.status}"


class DailyContentPlanItem(models.Model):
    """One destination intent within an ordered editorial selection group."""

    class RationaleCode(models.TextChoices):
        PRE_MATCH_PRIORITY = "pre_match_priority", "Pre-match priority"
        DAILY_PREDICTION = "daily_prediction", "Daily prediction"
        WEEKEND_RADAR = "weekend_radar", "Weekend Radar"
        ROUND_RECAP = "round_recap", "Round recap"
        RECENT_POST_MATCH = "recent_post_match", "Recent post-match"
        FALLBACK_AVAILABLE_CONTENT = (
            "fallback_available_content",
            "Fallback available content",
        )

    plan = models.ForeignKey(
        DailyContentPlan,
        on_delete=models.CASCADE,
        related_name="items",
    )
    position = models.PositiveIntegerField(validators=[MinValueValidator(0)])
    slot_key = models.CharField(max_length=64)
    selection_group_key = models.CharField(max_length=255)
    publication_job = models.OneToOneField(
        PublicationJob,
        on_delete=models.PROTECT,
        related_name="daily_plan_item",
    )
    scheduled_for = models.DateTimeField()
    rationale_code = models.CharField(
        max_length=32,
        choices=RationaleCode.choices,
    )

    class Meta:
        ordering = ["position", "id"]
        constraints = [
            models.CheckConstraint(
                condition=Q(position__gte=0),
                name="content_daily_plan_position_nonnegative",
            ),
            models.UniqueConstraint(
                fields=["plan", "position"],
                name="content_daily_plan_position_unique",
            ),
        ]
        indexes = [
            models.Index(
                fields=["plan", "selection_group_key"],
                name="content_plan_selection_idx",
            ),
        ]

    @property
    def content_item(self):
        job = self.publication_job
        if job.render_id:
            return job.render.content_item
        if job.graphic_render_id:
            return job.graphic_render.content_item
        return job.carousel_render.content_item

    def clean(self):
        super().clean()
        errors = {}
        if self.scheduled_for and timezone.is_naive(self.scheduled_for):
            errors["scheduled_for"] = "Planned publication time must be timezone-aware."
        if self.plan_id and self.scheduled_for and not timezone.is_naive(
            self.scheduled_for
        ):
            try:
                local_date = self.scheduled_for.astimezone(
                    ZoneInfo(self.plan.timezone)
                ).date()
            except (ZoneInfoNotFoundError, ValueError, TypeError):
                local_date = None
            if local_date != self.plan.planning_date:
                errors["scheduled_for"] = (
                    "Planned publication time must fall on the plan's local date."
                )
        if self.publication_job_id and self.publication_job.scheduled_for is not None:
            errors["publication_job"] = (
                "Daily plan time must not be copied to an unapproved publication job."
            )
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.plan_id} | {self.position} | {self.slot_key}"
