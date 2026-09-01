from django.db import models


class ApiFootballHistoricalCursor(models.Model):

    class Phase(models.TextChoices):
        DISCOVERY = "discovery", "Discovery"
        DETAILS = "details", "Details"
        COMPLETE = "complete", "Complete"

    key = models.CharField(
        max_length=100,
        unique=True,
        default="global_history_v1",
    )

    start_date = models.DateField()

    end_date = models.DateField()

    next_date = models.DateField()

    phase = models.CharField(
        max_length=20,
        choices=Phase.choices,
        default=Phase.DISCOVERY,
    )

    current_fixture_ids = models.JSONField(
        default=list,
        blank=True,
    )

    dates_completed = models.PositiveBigIntegerField(
        default=0,
    )

    fixtures_discovered = models.PositiveBigIntegerField(
        default=0,
    )

    detail_batches_completed = models.PositiveBigIntegerField(
        default=0,
    )

    detailed_fixtures_saved = models.PositiveBigIntegerField(
        default=0,
    )

    api_requests_used = models.PositiveBigIntegerField(
        default=0,
    )

    metadata = models.JSONField(
        default=dict,
        blank=True,
    )

    last_error = models.TextField(
        blank=True,
    )

    started_at = models.DateTimeField(
        auto_now_add=True,
    )

    last_run_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    completed_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    updated_at = models.DateTimeField(
        auto_now=True,
    )

    class Meta:
        ordering = [
            "key",
        ]

    def __str__(self):
        return (
            f"{self.key}: "
            f"{self.next_date} "
            f"[{self.phase}]"
        )