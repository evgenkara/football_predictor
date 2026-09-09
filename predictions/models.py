from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import F, Q
from django.utils import timezone

from predictions.services.snapshots import validate_markets_payload


def _validate_identifier(value, field_name):
    if not isinstance(value, str) or not value.strip():
        raise ValidationError({field_name: "A meaningful non-empty identifier is required."})
    if value != value.strip():
        raise ValidationError({field_name: "Leading or trailing whitespace is not allowed."})


class PredictionSnapshot(models.Model):
    """Immutable, provider-neutral output from one Magicscore model run."""

    match = models.ForeignKey(
        "football.Match",
        on_delete=models.PROTECT,
        related_name="prediction_snapshots",
    )

    model_run_key = models.CharField(max_length=255)
    model_name = models.CharField(max_length=64)
    model_version = models.CharField(max_length=64)
    feature_version = models.CharField(max_length=64)
    calibration_version = models.CharField(
        max_length=64,
        null=True,
        blank=True,
    )

    generated_at = models.DateTimeField(db_index=True)
    data_cutoff_at = models.DateTimeField()
    training_cutoff_at = models.DateTimeField(null=True, blank=True)
    training_dataset_id = models.CharField(max_length=128, blank=True, default="")

    code_revision = models.CharField(max_length=128)
    artifact_version = models.CharField(max_length=128, blank=True, default="")
    artifact_hash = models.CharField(max_length=64, blank=True, default="")

    markets_schema_version = models.CharField(max_length=32)
    markets = models.JSONField()
    created_at = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        ordering = ["-generated_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["match", "model_run_key", "data_cutoff_at"],
                name="unique_prediction_snapshot_run_cutoff",
            ),
            models.CheckConstraint(
                condition=Q(data_cutoff_at__lte=F("generated_at")),
                name="prediction_data_cutoff_lte_generated",
            ),
            models.CheckConstraint(
                condition=(
                    Q(training_cutoff_at__isnull=True)
                    | Q(training_cutoff_at__lte=F("data_cutoff_at"))
                ),
                name="prediction_training_cutoff_lte_data",
            ),
        ]
        indexes = [
            models.Index(fields=["match", "-generated_at"]),
            models.Index(fields=["model_name", "model_version"]),
        ]

    def clean(self):
        super().clean()
        for field_name in (
            "model_run_key",
            "model_name",
            "model_version",
            "feature_version",
            "code_revision",
            "markets_schema_version",
        ):
            _validate_identifier(getattr(self, field_name), field_name)

        if self.calibration_version is not None:
            _validate_identifier(self.calibration_version, "calibration_version")
        for field_name in ("training_dataset_id", "artifact_version"):
            value = getattr(self, field_name)
            if value:
                _validate_identifier(value, field_name)

        errors = {}
        for field_name in ("generated_at", "data_cutoff_at", "training_cutoff_at"):
            value = getattr(self, field_name)
            if value is not None and timezone.is_naive(value):
                errors[field_name] = "A timezone-aware timestamp is required."

        if (
            self.generated_at
            and self.data_cutoff_at
            and timezone.is_aware(self.generated_at)
            and timezone.is_aware(self.data_cutoff_at)
        ):
            if self.data_cutoff_at > self.generated_at:
                errors["data_cutoff_at"] = "Data cutoff cannot be after generation."
        if (
            self.training_cutoff_at
            and self.data_cutoff_at
            and timezone.is_aware(self.training_cutoff_at)
            and timezone.is_aware(self.data_cutoff_at)
        ):
            if self.training_cutoff_at > self.data_cutoff_at:
                errors["training_cutoff_at"] = "Training cutoff cannot be after data cutoff."

        if bool(self.artifact_version) != bool(self.artifact_hash):
            errors["artifact_hash"] = (
                "Artifact version and SHA-256 hash must either both be set or both be absent."
            )
        if self.artifact_hash:
            normalized_hash = self.artifact_hash.lower()
            if len(self.artifact_hash) != 64 or any(
                character not in "0123456789abcdef" for character in normalized_hash
            ):
                errors["artifact_hash"] = "Artifact hash must be a 64-character SHA-256 hex digest."

        try:
            validate_markets_payload(self.markets_schema_version, self.markets)
        except ValidationError as exc:
            errors["markets"] = exc.messages

        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError("PredictionSnapshot rows are immutable; create a new snapshot.")
        self.full_clean()
        return super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.match} | {self.model_name}:{self.model_version} | {self.generated_at}"


class PredictionPublication(models.Model):
    """Mutable current-selection pointer; the referenced snapshot stays immutable."""

    match = models.OneToOneField(
        "football.Match",
        on_delete=models.PROTECT,
        related_name="official_prediction_publication",
    )
    snapshot = models.OneToOneField(
        PredictionSnapshot,
        on_delete=models.PROTECT,
        related_name="official_publication",
    )
    published_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["match_id"]

    def clean(self):
        super().clean()
        errors = {}
        if self.snapshot_id and self.match_id:
            if self.snapshot.match_id != self.match_id:
                errors["snapshot"] = "Published snapshot must belong to the selected match."
            elif self.snapshot.data_cutoff_at >= self.match.start_timestamp:
                errors["snapshot"] = (
                    "Official pre-match snapshot data cutoff must be before kickoff."
                )
        if self.published_at and timezone.is_naive(self.published_at):
            errors["published_at"] = "A timezone-aware timestamp is required."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.match} | snapshot {self.snapshot_id}"


class ProspectiveBet(models.Model):

    class Decision(models.TextChoices):
        BET = "BET", "Bet"
        NO_BET = "NO_BET", "No bet"
        NO_ODDS = "NO_ODDS", "No usable odds"

    # -------------------------------------------------
    # Strategy identity
    # -------------------------------------------------

    strategy_version = models.CharField(
        max_length=64,
        default="home_o15_poisson_v1",
    )

    match = models.ForeignKey(
        "football.Match",
        on_delete=models.PROTECT,
        related_name="prospective_bets",
    )

    oddspapi_fixture_id = models.CharField(
        max_length=64,
        blank=True,
        default="",
    )

    bookmaker = models.CharField(
        max_length=32,
        default="pinnacle",
    )

    market = models.CharField(
        max_length=64,
        default="home_team_over_1_5",
    )

    market_id = models.CharField(
        max_length=32,
        default="10226",
    )

    # -------------------------------------------------
    # Timing
    # -------------------------------------------------

    kickoff = models.DateTimeField()

    target_decision_time = models.DateTimeField()

    recorded_at = models.DateTimeField(
        auto_now_add=True,
    )

    # -------------------------------------------------
    # Model
    # -------------------------------------------------

    model_probability = models.FloatField(
        null=True,
        blank=True,
    )

    lambda_home = models.FloatField(
        null=True,
        blank=True,
    )

    # -------------------------------------------------
    # Market
    # -------------------------------------------------

    over_odds = models.FloatField(
        null=True,
        blank=True,
    )

    under_odds = models.FloatField(
        null=True,
        blank=True,
    )

    market_fair_probability = models.FloatField(
        null=True,
        blank=True,
    )

    overround = models.FloatField(
        null=True,
        blank=True,
    )

    edge = models.FloatField(
        null=True,
        blank=True,
    )

    expected_value = models.FloatField(
        null=True,
        blank=True,
    )

    quote_changed_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    quote_age_seconds = models.FloatField(
        null=True,
        blank=True,
    )

    # -------------------------------------------------
    # Decision
    # -------------------------------------------------

    decision = models.CharField(
        max_length=16,
        choices=Decision.choices,
    )

    reason = models.CharField(
        max_length=255,
        blank=True,
        default="",
    )

    # -------------------------------------------------
    # Snapshot for audit / reproducibility
    # -------------------------------------------------

    raw_odds = models.JSONField(
        default=dict,
        blank=True,
    )

    # -------------------------------------------------
    # Settlement — filled ONLY after match
    # -------------------------------------------------

    settled = models.BooleanField(
        default=False,
    )

    actual_event = models.BooleanField(
        null=True,
        blank=True,
    )

    profit = models.FloatField(
        null=True,
        blank=True,
    )

    settled_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=[
                    "match",
                    "strategy_version",
                ],
                name=(
                    "unique_prospective_"
                    "strategy_match"
                ),
            )
        ]

        ordering = [
            "kickoff",
        ]

    def __str__(self):
        return (
            f"{self.match} | "
            f"{self.strategy_version} | "
            f"{self.decision}"
        )

class ApiFootballPredictionSnapshot(models.Model):

    class SnapshotLabel(models.TextChoices):
        T24 = "T24", "T-24h"

    match = models.ForeignKey(
        "football.Match",
        on_delete=models.PROTECT,
        related_name="api_football_prediction_snapshots",
    )

    fixture_id = models.CharField(
        max_length=128,
        db_index=True,
    )

    snapshot_label = models.CharField(
        max_length=16,
        choices=SnapshotLabel.choices,
        default=SnapshotLabel.T24,
    )

    kickoff = models.DateTimeField()

    captured_at = models.DateTimeField(
        auto_now_add=True,
        db_index=True,
    )

    hours_to_kickoff = models.FloatField()

    # ---------------------------------------------
    # Prediction availability
    # ---------------------------------------------

    available = models.BooleanField(
        default=False,
    )

    # ---------------------------------------------
    # 1X2
    # ---------------------------------------------

    home_probability = models.FloatField(
        null=True,
        blank=True,
    )

    draw_probability = models.FloatField(
        null=True,
        blank=True,
    )

    away_probability = models.FloatField(
        null=True,
        blank=True,
    )

    # ---------------------------------------------
    # API-Football prediction
    # ---------------------------------------------

    winner_team_id = models.CharField(
        max_length=128,
        blank=True,
        default="",
    )

    winner_name = models.CharField(
        max_length=255,
        blank=True,
        default="",
    )

    winner_comment = models.CharField(
        max_length=500,
        blank=True,
        default="",
    )

    win_or_draw = models.BooleanField(
        null=True,
        blank=True,
    )

    under_over = models.CharField(
        max_length=64,
        blank=True,
        default="",
    )

    home_goals_line = models.CharField(
        max_length=32,
        blank=True,
        default="",
    )

    away_goals_line = models.CharField(
        max_length=32,
        blank=True,
        default="",
    )

    advice = models.TextField(
        blank=True,
        default="",
    )

    # Full response is the audit source of truth.
    raw_data = models.JSONField(
        default=dict,
        blank=True,
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=[
                    "match",
                    "snapshot_label",
                ],
                name=(
                    "unique_api_football_"
                    "prediction_match_snapshot"
                ),
            ),
        ]

        indexes = [
            models.Index(
                fields=[
                    "snapshot_label",
                    "captured_at",
                ]
            ),
            models.Index(
                fields=[
                    "available",
                    "kickoff",
                ]
            ),
        ]

        ordering = [
            "-captured_at",
        ]

    def __str__(self):
        return (
            f"{self.match} | "
            f"{self.snapshot_label} | "
            f"{self.home_probability}/"
            f"{self.draw_probability}/"
            f"{self.away_probability}"
        )


class ApiFootballInjurySnapshot(models.Model):

    class SnapshotLabel(models.TextChoices):
        T24 = "T24", "T-24h"

    match = models.ForeignKey(
        "football.Match",
        on_delete=models.PROTECT,
        related_name="api_football_injury_snapshots",
    )

    fixture_id = models.CharField(
        max_length=128,
        db_index=True,
    )

    snapshot_label = models.CharField(
        max_length=16,
        choices=SnapshotLabel.choices,
        default=SnapshotLabel.T24,
        db_index=True,
    )

    kickoff = models.DateTimeField(
        db_index=True,
    )

    captured_at = models.DateTimeField(
        default=timezone.now,
        db_index=True,
    )

    hours_to_kickoff = models.FloatField()

    available = models.BooleanField(
        default=False,
        db_index=True,
    )

    injury_count = models.PositiveIntegerField(
        default=0,
    )

    # Full endpoint response is the only injury source of truth.
    raw_data = models.JSONField(
        default=dict,
        blank=True,
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=[
                    "match",
                    "snapshot_label",
                ],
                name=(
                    "unique_api_football_"
                    "injury_match_snapshot"
                ),
            ),
            models.CheckConstraint(
                condition=models.Q(
                    captured_at__lt=models.F("kickoff")
                ),
                name=(
                    "api_football_injury_"
                    "captured_before_kickoff"
                ),
            ),
        ]

        ordering = [
            "-captured_at",
        ]

    def __str__(self):
        return (
            f"{self.match} | "
            f"{self.snapshot_label} | "
            f"injuries={self.injury_count}"
        )


class ApiFootballOddsSnapshot(models.Model):

    class SnapshotLabel(models.TextChoices):
        T24 = "T24", "T-24h"

    match = models.ForeignKey(
        "football.Match",
        on_delete=models.PROTECT,
        related_name="api_football_odds_snapshots",
    )

    fixture_id = models.CharField(
        max_length=128,
        db_index=True,
    )

    snapshot_label = models.CharField(
        max_length=16,
        choices=SnapshotLabel.choices,
        default=SnapshotLabel.T24,
        db_index=True,
    )

    kickoff = models.DateTimeField(
        db_index=True,
    )

    captured_at = models.DateTimeField(
        default=timezone.now,
        db_index=True,
    )

    hours_to_kickoff = models.FloatField()

    available = models.BooleanField(
        default=False,
        db_index=True,
    )

    source_updated_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    bookmaker_count = models.PositiveIntegerField(
        default=0,
        help_text=(
            "Unique bookmaker IDs (or names when no ID is present) "
            "in the complete paginated snapshot."
        ),
    )

    bet_count = models.PositiveIntegerField(
        default=0,
        help_text=(
            "Total bookmaker/bet blocks in the complete paginated "
            "snapshot."
        ),
    )

    # Contains every raw API page; no copy is written to RawMatchData.
    raw_data = models.JSONField(
        default=dict,
        blank=True,
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=[
                    "match",
                    "snapshot_label",
                ],
                name=(
                    "unique_api_football_"
                    "odds_match_snapshot"
                ),
            ),
            models.CheckConstraint(
                condition=models.Q(
                    captured_at__lt=models.F("kickoff")
                ),
                name=(
                    "api_football_odds_"
                    "captured_before_kickoff"
                ),
            ),
        ]

        ordering = [
            "-captured_at",
        ]

    def __str__(self):
        return (
            f"{self.match} | "
            f"{self.snapshot_label} | "
            f"bookmakers={self.bookmaker_count}"
        )
