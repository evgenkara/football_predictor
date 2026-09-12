from django.db import models
from django.utils import timezone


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


class ApiFootballOddsCollectionState(models.Model):
    """Operational T24 state; never edits the retained research observation."""
    match = models.OneToOneField('football.Match', on_delete=models.CASCADE)
    fixture_id = models.CharField(max_length=64)
    selected_kickoff = models.DateTimeField()
    first_seen_at = models.DateTimeField()
    first_attempted_at = models.DateTimeField(null=True)
    last_attempt_at = models.DateTimeField(null=True)
    attempt_started_at = models.DateTimeField(null=True)
    attempts = models.PositiveIntegerField(default=0)
    consecutive_empty = models.PositiveIntegerField(default=0)
    coverage_supported = models.BooleanField(null=True)
    quarantined_at = models.DateTimeField(null=True)
    quarantine_reason = models.TextField(blank=True)
