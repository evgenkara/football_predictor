from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils import timezone


class Language(models.TextChoices):
    RU = "RU", "Russian"
    EN = "EN", "English"


class ChronicleEntry(models.Model):
    """A canonical project event. Facts and metrics are language-independent data."""

    class Category(models.TextChoices):
        MODEL = "MODEL", "Model"
        DATA = "DATA", "Data"
        PREDICTIONS = "PREDICTIONS", "Predictions"
        PRODUCT = "PRODUCT", "Product"
        TELEGRAM = "TELEGRAM", "Telegram"
        ANDROID = "ANDROID", "Android"
        API = "API", "API"
        BUSINESS = "BUSINESS", "Business"
        MILESTONE = "MILESTONE", "Milestone"
        EXPERIMENT = "EXPERIMENT", "Experiment"
        RELEASE = "RELEASE", "Release"
        SYSTEM = "SYSTEM", "System"

    class Visibility(models.TextChoices):
        INTERNAL = "INTERNAL", "Internal"
        PUBLIC = "PUBLIC", "Public"

    class SourceType(models.TextChoices):
        MANUAL = "MANUAL", "Manual"
        SYSTEM = "SYSTEM", "System"
        REPORT = "REPORT", "Report"
        GIT = "GIT", "Git"
        TELEGRAM = "TELEGRAM", "Telegram"
        MODEL = "MODEL", "Model"

    event_key = models.SlugField(max_length=128, unique=True)
    occurred_at = models.DateTimeField()
    category = models.CharField(max_length=16, choices=Category.choices)
    title = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    facts = models.JSONField(default=dict, blank=True, help_text="Language-independent event facts; no rendered post text.")
    metrics = models.JSONField(default=dict, blank=True, help_text="Language-independent numeric or structured metrics.")
    model_version = models.CharField(max_length=128, blank=True)
    importance = models.PositiveSmallIntegerField(
        default=3, validators=[MinValueValidator(1), MaxValueValidator(5)]
    )
    visibility = models.CharField(
        max_length=8, choices=Visibility.choices, default=Visibility.INTERNAL
    )
    source_type = models.CharField(
        max_length=16, choices=SourceType.choices, default=SourceType.MANUAL
    )
    source_ref = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("-occurred_at", "-id")
        verbose_name_plural = "chronicle entries"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(importance__gte=1, importance__lte=5),
                name="chronicle_entry_importance_1_5",
            )
        ]

    def __str__(self):
        return self.title


class CommunityPlatform(models.Model):
    class LinkPolicy(models.TextChoices):
        ALLOWED = "ALLOWED", "Allowed"
        RESTRICTED = "RESTRICTED", "Restricted"
        REVIEW = "REVIEW", "Review"
        UNKNOWN = "UNKNOWN", "Unknown"

    name = models.CharField(max_length=128)
    slug = models.SlugField(max_length=128, unique=True)
    base_url = models.URLField(blank=True)
    default_language = models.CharField(max_length=2, choices=Language.choices)
    style_profile = models.CharField(max_length=128)
    active = models.BooleanField(default=True)
    link_policy = models.CharField(
        max_length=16, choices=LinkPolicy.choices, default=LinkPolicy.UNKNOWN
    )
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("name",)

    def __str__(self):
        return self.name


class CommunityThread(models.Model):
    class Status(models.TextChoices):
        PLANNED = "PLANNED", "Planned"
        ACTIVE = "ACTIVE", "Active"
        PAUSED = "PAUSED", "Paused"
        CLOSED = "CLOSED", "Closed"

    platform = models.ForeignKey(
        CommunityPlatform, on_delete=models.PROTECT, related_name="threads"
    )
    name = models.CharField(max_length=255)
    url = models.URLField(blank=True)
    language = models.CharField(max_length=2, choices=Language.choices, blank=True)
    style_profile = models.CharField(max_length=128, blank=True)
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.PLANNED)
    acquisition_code = models.CharField(max_length=128, blank=True)
    last_post_at = models.DateTimeField(null=True, blank=True)
    next_post_at = models.DateTimeField(null=True, blank=True)
    min_update_interval_days = models.PositiveSmallIntegerField(null=True, blank=True)
    links_allowed = models.BooleanField(null=True, blank=True)
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("platform", "name")

    @property
    def effective_language(self):
        return self.language or self.platform.default_language

    @property
    def effective_style_profile(self):
        return self.style_profile or self.platform.style_profile

    def __str__(self):
        return f"{self.platform.name}: {self.name}"


class CommunityDraft(models.Model):
    class Status(models.TextChoices):
        DRAFT = "DRAFT", "Draft"
        REVIEWED = "REVIEWED", "Reviewed"
        PUBLISHED = "PUBLISHED", "Published"
        SKIPPED = "SKIPPED", "Skipped"

    chronicle_entry = models.ForeignKey(
        ChronicleEntry, on_delete=models.PROTECT, related_name="community_drafts"
    )
    thread = models.ForeignKey(
        CommunityThread, on_delete=models.PROTECT, related_name="drafts"
    )
    language = models.CharField(max_length=2, choices=Language.choices)
    style_profile = models.CharField(max_length=128)
    title = models.CharField(max_length=255, blank=True)
    body = models.TextField()
    status = models.CharField(max_length=9, choices=Status.choices, default=Status.DRAFT)
    generated_at = models.DateTimeField(default=timezone.now)
    published_at = models.DateTimeField(null=True, blank=True)
    external_post_url = models.URLField(blank=True)
    generator_metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("-generated_at", "-id")
        constraints = [
            models.UniqueConstraint(
                fields=("chronicle_entry", "thread"),
                name="unique_community_draft_entry_thread",
            )
        ]

    def __str__(self):
        return f"{self.thread}: {self.chronicle_entry.title}"
