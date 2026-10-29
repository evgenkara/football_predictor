import math

from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone

from football.models import ExternalProvider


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
        T48 = "T48", "T-48h"
        T24 = "T24", "T-24h"
        T6 = "T6", "T-6h"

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

    captured_at = models.DateTimeField(default=timezone.now, db_index=True)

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
                fields=["match", "snapshot_label", "kickoff", "captured_at"],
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
        T48 = "T48", "T-48h"
        T24 = "T24", "T-24h"
        T6 = "T6", "T-6h"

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
                fields=["match", "snapshot_label", "kickoff", "captured_at"],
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
        T48 = "T48", "T-48h"
        T24 = "T24", "T-24h"
        T6 = "T6", "T-6h"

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
                fields=["match", "snapshot_label", "kickoff", "captured_at"],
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


class OddsPapiOddsSnapshot(models.Model):
    """Immutable OddsPapi bookmaker receipt plus mutable normalization state."""

    class SnapshotLabel(models.TextChoices):
        T24 = "T24", "T-24h"
        T6 = "T6", "T-6h"
        T1 = "T1", "T-1h"
        CLOSE = "CLOSE", "Close"

    class NormalizationStatus(models.TextChoices):
        PENDING = "pending", "Pending"
        SUCCESS = "success", "Success"
        ERROR = "error", "Error"

    IMMUTABLE_FIELDS = (
        "match_id",
        "fixture_id",
        "bookmaker",
        "snapshot_label",
        "kickoff",
        "captured_at",
        "hours_to_kickoff",
        "available",
        "market_count",
        "source_updated_at",
        "raw_data",
    )

    match = models.ForeignKey(
        "football.Match",
        on_delete=models.PROTECT,
        related_name="oddspapi_odds_snapshots",
    )
    fixture_id = models.CharField(max_length=128, db_index=True)
    bookmaker = models.CharField(max_length=64, db_index=True)
    snapshot_label = models.CharField(
        max_length=16,
        choices=SnapshotLabel.choices,
        db_index=True,
    )
    kickoff = models.DateTimeField(db_index=True)
    captured_at = models.DateTimeField(default=timezone.now, db_index=True)
    hours_to_kickoff = models.FloatField()
    available = models.BooleanField(default=False, db_index=True)
    market_count = models.PositiveIntegerField(default=0)
    source_updated_at = models.DateTimeField(null=True, blank=True)
    raw_data = models.JSONField(default=dict)
    normalization_status = models.CharField(
        max_length=16,
        choices=NormalizationStatus.choices,
        default=NormalizationStatus.PENDING,
        db_index=True,
    )
    normalization_error = models.TextField(blank=True, default="")
    normalized_at = models.DateTimeField(null=True, blank=True)

    # Version of the canonical normalizer that has successfully processed
    # this immutable raw receipt. Blank means legacy / not version-tracked.
    normalization_version = models.CharField(
        max_length=32,
        blank=True,
        default="",
        db_index=True,
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("match", "bookmaker", "snapshot_label"),
                name="uniq_oddspapi_match_book_label",
            ),
            models.CheckConstraint(
                condition=(
                    ~models.Q(snapshot_label__in=("T24", "T6", "T1"))
                    | models.Q(captured_at__lt=models.F("kickoff"))
                ),
                name="oddspapi_scheduled_before_kick",
            ),
        ]
        indexes = [
            models.Index(
                fields=("bookmaker", "snapshot_label", "kickoff"),
                name="oddspapi_book_label_kick_idx",
            ),
            models.Index(
                fields=("available", "kickoff"),
                name="oddspapi_available_kick_idx",
            ),
        ]
        ordering = ("-captured_at",)

    def save(self, *args, **kwargs):
        if self.pk:
            original = type(self).objects.filter(pk=self.pk).values(
                *self.IMMUTABLE_FIELDS
            ).first()
            if original:
                changed = [
                    field for field in self.IMMUTABLE_FIELDS
                    if getattr(self, field) != original[field]
                ]
                if changed:
                    raise ValidationError(
                        "Raw OddsPapi snapshot fields are immutable: "
                        + ", ".join(changed)
                    )
        return super().save(*args, **kwargs)


class CanonicalOddsQuote(models.Model):
    """A rebuildable canonical selection derived from an immutable receipt."""

    class Period(models.TextChoices):
        FULL_TIME = "FULL_TIME", "Full time"
        FIRST_HALF = "FIRST_HALF", "First half"
        SECOND_HALF = "SECOND_HALF", "Second half"

    class MarketFamily(models.TextChoices):
        RESULT_1X2 = "RESULT_1X2", "1X2"
        BTTS = "BTTS", "Both teams to score"
        DOUBLE_CHANCE = "DOUBLE_CHANCE", "Double chance"
        TOTALS = "TOTALS", "Totals"
        ASIAN_HANDICAP = "ASIAN_HANDICAP", "Asian handicap"
        TEAM_TOTAL = "TEAM_TOTAL", "Team total"

        CORNERS_TOTAL = "CORNERS_TOTAL", "Corners total"
        CORNERS_TEAM_TOTAL = "CORNERS_TEAM_TOTAL", "Corners team total"
        CORNERS_ASIAN_HANDICAP = (
            "CORNERS_ASIAN_HANDICAP",
            "Corners Asian handicap",
        )
        CORNERS_1X2 = "CORNERS_1X2", "Corners 1X2"

        YELLOW_CARDS_TOTAL = (
            "YELLOW_CARDS_TOTAL",
            "Yellow cards total",
        )
        YELLOW_CARDS_TEAM_TOTAL = (
            "YELLOW_CARDS_TEAM_TOTAL",
            "Yellow cards team total",
        )
        YELLOW_CARDS_ASIAN_HANDICAP = (
            "YELLOW_CARDS_ASIAN_HANDICAP",
            "Yellow cards Asian handicap",
        )
        YELLOW_CARDS_1X2 = (
            "YELLOW_CARDS_1X2",
            "Yellow cards 1X2",
        )

    class TeamScope(models.TextChoices):
        NONE = "NONE", "None"
        HOME = "HOME", "Home"
        AWAY = "AWAY", "Away"

    class Selection(models.TextChoices):
        HOME = "HOME", "Home"
        DRAW = "DRAW", "Draw"
        AWAY = "AWAY", "Away"
        YES = "YES", "Yes"
        NO = "NO", "No"
        HOME_DRAW = "HOME_DRAW", "Home or draw"
        DRAW_AWAY = "DRAW_AWAY", "Draw or away"
        HOME_AWAY = "HOME_AWAY", "Home or away"
        OVER = "OVER", "Over"
        UNDER = "UNDER", "Under"

    match = models.ForeignKey(
        "football.Match",
        on_delete=models.PROTECT,
        related_name="canonical_odds_quotes",
    )
    # Odds-source namespace, intentionally independent from
    # football.ExternalProvider (entity identity providers).
    provider = models.CharField(
        max_length=32,
        db_index=True,
    )
    bookmaker = models.CharField(max_length=64, db_index=True)
    snapshot_label = models.CharField(max_length=16, db_index=True)
    period = models.CharField(max_length=24, choices=Period.choices)
    market_family = models.CharField(max_length=32, choices=MarketFamily.choices)
    team_scope = models.CharField(
        max_length=16,
        choices=TeamScope.choices,
        default=TeamScope.NONE,
    )
    line = models.DecimalField(
        max_digits=9,
        decimal_places=3,
        null=True,
        blank=True,
    )
    selection = models.CharField(max_length=24, choices=Selection.choices)
    decimal_odds = models.DecimalField(max_digits=10, decimal_places=4)
    source_market_id = models.CharField(max_length=128)
    source_updated_at = models.DateTimeField(null=True, blank=True)
    captured_at = models.DateTimeField(db_index=True)
    normalizer_version = models.CharField(max_length=32, default="oddspapi_v1")
    # Legacy/direct receipt reference for OddsPapi. Other providers use
    # the generic provenance fields below.
    oddspapi_snapshot = models.ForeignKey(
        OddsPapiOddsSnapshot,
        on_delete=models.PROTECT,
        related_name="canonical_quotes",
        null=True,
        blank=True,
    )

    # Provider-agnostic immutable receipt identity.
    #
    # Examples:
    #   oddspapi:823
    #   api_football:17518
    #   beton_altenar:20261004T170004252537Z_today.json
    source_snapshot_key = models.CharField(
        max_length=255,
        null=True,
        blank=True,
        db_index=True,
    )
    source_event_id = models.CharField(
        max_length=128,
        null=True,
        blank=True,
        db_index=True,
    )
    source_provenance = models.JSONField(
        default=dict,
        blank=True,
    )

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(decimal_odds__gt=1),
                name="canonical_decimal_odds_gt_one",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(
                        market_family__in=(
                            "TOTALS",
                            "ASIAN_HANDICAP",
                            "TEAM_TOTAL",
                            "CORNERS_TOTAL",
                            "CORNERS_TEAM_TOTAL",
                            "CORNERS_ASIAN_HANDICAP",
                            "YELLOW_CARDS_TOTAL",
                            "YELLOW_CARDS_TEAM_TOTAL",
                            "YELLOW_CARDS_ASIAN_HANDICAP",
                        ),
                        line__isnull=False,
                    )
                    | models.Q(
                        market_family__in=(
                            "RESULT_1X2",
                            "BTTS",
                            "DOUBLE_CHANCE",
                            "CORNERS_1X2",
                            "YELLOW_CARDS_1X2",
                        ),
                        line__isnull=True,
                    )
                ),
                name="canonical_line_matches_family",
            ),
            models.UniqueConstraint(
                fields=(
                    "oddspapi_snapshot", "period", "market_family",
                    "team_scope", "selection",
                ),
                condition=models.Q(line__isnull=True),
                name="uniq_canonical_oddspapi_no_line",
            ),
            models.UniqueConstraint(
                fields=(
                    "oddspapi_snapshot", "period", "market_family",
                    "team_scope", "line", "selection",
                ),
                condition=models.Q(line__isnull=False),
                name="uniq_canonical_oddspapi_line",
            ),
                    models.UniqueConstraint(
                fields=(
                    "provider",
                    "source_snapshot_key",
                    "match",
                    "bookmaker",
                    "period",
                    "market_family",
                    "team_scope",
                    "selection",
                ),
                condition=models.Q(
                    source_snapshot_key__isnull=False,
                    line__isnull=True,
                ),
                name="uniq_canonical_source_no_line",
            ),
            models.UniqueConstraint(
                fields=(
                    "provider",
                    "source_snapshot_key",
                    "match",
                    "bookmaker",
                    "period",
                    "market_family",
                    "team_scope",
                    "line",
                    "selection",
                ),
                condition=models.Q(
                    source_snapshot_key__isnull=False,
                    line__isnull=False,
                ),
                name="uniq_canonical_source_line",
            ),
]
        indexes = [
            models.Index(
                fields=(
                    "match", "market_family", "period", "team_scope",
                    "line", "captured_at",
                ),
                name="canonical_match_market_idx",
            ),
            models.Index(
                fields=("provider", "bookmaker", "captured_at"),
                name="canonical_provider_book_idx",
            ),
            models.Index(
                fields=("source_updated_at",),
                name="canonical_source_updated_idx",
            ),
        ]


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


class ApiFootballPrematchCollectionState(models.Model):
    """Retry/dedup state; immutable source observations live in snapshots."""

    class Kind(models.TextChoices):
        PREDICTIONS = "predictions", "Predictions"
        INJURIES = "injuries", "Injuries"
        ODDS = "odds", "Odds"

    class Status(models.TextChoices):
        DUE = "due", "Due"
        EMPTY = "empty", "Empty"
        ERROR = "error", "Error"
        CAPTURED = "captured", "Captured"
        UNAVAILABLE = "unavailable", "Provider unavailable"
        BLOCKED = "blocked", "Blocked"

    match = models.ForeignKey("football.Match", on_delete=models.CASCADE)
    kind = models.CharField(max_length=16, choices=Kind.choices)
    snapshot_label = models.CharField(max_length=16)
    fixture_id = models.CharField(max_length=128)
    selected_kickoff = models.DateTimeField()
    status = models.CharField(
        max_length=16, choices=Status.choices, default=Status.DUE, db_index=True,
    )
    first_seen_at = models.DateTimeField(default=timezone.now)
    last_attempt_at = models.DateTimeField(null=True, blank=True)
    next_attempt_at = models.DateTimeField(null=True, blank=True, db_index=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    consecutive_empty = models.PositiveSmallIntegerField(default=0)
    last_error = models.CharField(max_length=255, blank=True, default="")

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("match", "kind", "snapshot_label", "selected_kickoff"),
                name="uniq_api_football_prematch_state_slot",
            ),
        ]
        indexes = [
            models.Index(
                fields=("kind", "status", "next_attempt_at"),
                name="api_football_prematch_due_idx",
            ),
        ]


class MagicscorePredictionSnapshot(models.Model):
    """An immutable pre-kickoff v0.9.1 prediction with mutable settlement."""

    class Outcome(models.TextChoices):
        HOME = "H", "Home"
        DRAW = "D", "Draw"
        AWAY = "A", "Away"

    class SettlementStatus(models.TextChoices):
        PENDING = "PENDING", "Pending"
        SETTLED = "SETTLED", "Settled"
        VOID = "VOID", "Void"

    PREDICTION_FIELDS = (
        "match_id",
        "model_version",
        "snapshot_label",
        "kickoff",
        "generated_at",
        "data_cutoff",
        "artifact_fit_cutoff",
        "p_home",
        "p_draw",
        "p_away",
        "predicted_outcome",
        "confidence",
        "high_confidence",
        "hc_threshold",
        "ad_p_home",
        "ad_p_draw",
        "ad_p_away",
        "ad_lambda_home",
        "ad_lambda_away",
        "sos_p_home",
        "sos_p_draw",
        "sos_p_away",
        "sos_lambda_home",
        "sos_lambda_away",
        "direct_p_home",
        "direct_p_draw",
        "direct_p_away",
        "metadata",
    )

    match = models.ForeignKey(
        "football.Match",
        on_delete=models.PROTECT,
        related_name="magicscore_prediction_snapshots",
    )
    model_version = models.CharField(max_length=64, db_index=True)
    snapshot_label = models.CharField(max_length=32, default="PROSPECTIVE")
    kickoff = models.DateTimeField()
    generated_at = models.DateTimeField(default=timezone.now, db_index=True)
    data_cutoff = models.DateTimeField()
    artifact_fit_cutoff = models.DateTimeField()

    p_home = models.FloatField()
    p_draw = models.FloatField()
    p_away = models.FloatField()
    predicted_outcome = models.CharField(max_length=1, choices=Outcome.choices)
    confidence = models.FloatField()
    high_confidence = models.BooleanField()
    hc_threshold = models.FloatField()

    ad_p_home = models.FloatField()
    ad_p_draw = models.FloatField()
    ad_p_away = models.FloatField()
    ad_lambda_home = models.FloatField()
    ad_lambda_away = models.FloatField()

    sos_p_home = models.FloatField()
    sos_p_draw = models.FloatField()
    sos_p_away = models.FloatField()
    sos_lambda_home = models.FloatField()
    sos_lambda_away = models.FloatField()

    direct_p_home = models.FloatField()
    direct_p_draw = models.FloatField()
    direct_p_away = models.FloatField()

    metadata = models.JSONField(default=dict, blank=True)

    settled = models.BooleanField(default=False, db_index=True)
    settlement_status = models.CharField(
        max_length=16,
        choices=SettlementStatus.choices,
        default=SettlementStatus.PENDING,
    )
    actual_outcome = models.CharField(max_length=1, blank=True, default="")
    correct = models.BooleanField(null=True, blank=True)
    home_score = models.IntegerField(null=True, blank=True)
    away_score = models.IntegerField(null=True, blank=True)
    settled_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("match", "model_version", "snapshot_label"),
                name="unique_magicscore_prediction_snapshot",
            ),
            models.CheckConstraint(
                condition=models.Q(generated_at__lt=models.F("kickoff")),
                name="magicscore_generated_before_kickoff",
            ),
            models.CheckConstraint(
                condition=models.Q(data_cutoff__lt=models.F("kickoff")),
                name="magicscore_data_cutoff_before_kickoff",
            ),
        ]
        ordering = ("-generated_at",)

    def clean(self):
        super().clean()
        errors = {}
        if self.generated_at and self.kickoff and self.generated_at >= self.kickoff:
            errors["generated_at"] = "generated_at must be strictly before kickoff."
        if self.data_cutoff and self.kickoff and self.data_cutoff >= self.kickoff:
            errors["data_cutoff"] = "data_cutoff must be strictly before kickoff."

        triplets = {
            "final": (self.p_home, self.p_draw, self.p_away),
            "attack/defense": (self.ad_p_home, self.ad_p_draw, self.ad_p_away),
            "SOS Poisson": (self.sos_p_home, self.sos_p_draw, self.sos_p_away),
            "direct": (self.direct_p_home, self.direct_p_draw, self.direct_p_away),
        }
        for label, values in triplets.items():
            if any(value is None for value in values):
                continue
            if not all(math.isfinite(value) and 0.0 <= value <= 1.0 for value in values):
                errors["p_home"] = f"{label} probabilities must be finite and in [0, 1]."
            elif not math.isclose(sum(values), 1.0, rel_tol=0.0, abs_tol=1e-6):
                errors["p_home"] = f"{label} probabilities must sum to 1."
        for field_name in (
            "confidence",
            "hc_threshold",
            "ad_lambda_home",
            "ad_lambda_away",
            "sos_lambda_home",
            "sos_lambda_away",
        ):
            value = getattr(self, field_name)
            if value is not None and not math.isfinite(value):
                errors[field_name] = f"{field_name} must be finite."
        if self.confidence is not None and not 0.0 <= self.confidence <= 1.0:
            errors["confidence"] = "confidence must be in [0, 1]."
        if self.hc_threshold is not None and not 0.0 <= self.hc_threshold <= 1.0:
            errors["hc_threshold"] = "hc_threshold must be in [0, 1]."
        if any(value is not None and value < 0.0 for value in (
            self.ad_lambda_home,
            self.ad_lambda_away,
            self.sos_lambda_home,
            self.sos_lambda_away,
        )):
            errors["ad_lambda_home"] = "Expected-goal lambdas cannot be negative."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if self.pk:
            original = type(self).objects.filter(pk=self.pk).values(
                *self.PREDICTION_FIELDS
            ).first()
            if original is not None:
                changed = [
                    field_name
                    for field_name in self.PREDICTION_FIELDS
                    if getattr(self, field_name) != original[field_name]
                ]
                if changed:
                    raise ValidationError(
                        "Prediction fields are immutable after creation: "
                        + ", ".join(changed)
                    )
        self.full_clean(validate_unique=False, validate_constraints=False)
        return super().save(*args, **kwargs)

    def __str__(self):
        return (
            f"{self.match} | {self.model_version} | "
            f"{self.snapshot_label} | {self.predicted_outcome}"
        )


class MagicscoreTelegramNotification(models.Model):
    """Delivery state for Magicscore prospective Telegram notifications."""

    snapshot = models.OneToOneField(
        "MagicscorePredictionSnapshot",
        on_delete=models.CASCADE,
        related_name="telegram_notification",
    )
    prediction_sent_at = models.DateTimeField(null=True, blank=True)
    result_sent_at = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return (
            f"snapshot={self.snapshot_id} "
            f"prediction_sent={bool(self.prediction_sent_at)} "
            f"result_sent={bool(self.result_sent_at)}"
        )


class MagicscoreTelegramSubscriber(models.Model):
    """A Telegram user subscribed to Magicscore prediction notifications."""

    telegram_user_id = models.BigIntegerField(unique=True)
    chat_id = models.BigIntegerField(db_index=True)

    username = models.CharField(max_length=255, blank=True, default="")
    first_name = models.CharField(max_length=255, blank=True, default="")
    language_code = models.CharField(max_length=16, default="en")

    is_active = models.BooleanField(default=True, db_index=True)
    is_reachable = models.BooleanField(null=True, blank=True, default=None, db_index=True)
    acquisition_source = models.CharField(max_length=128, blank=True, default="", db_index=True)
    acquisition_campaign = models.CharField(max_length=128, blank=True, default="", db_index=True)

    # Internal Magicscore administrator.
    # Do not infer admin privileges from subscription plan or PK in app code.
    is_admin = models.BooleanField(
        default=False,
        db_index=True,
    )

    class Plan(models.TextChoices):
        FREE = "free", "Free"
        PLUS = "plus", "Plus"
        PRO = "pro", "Pro"

    plan = models.CharField(
        max_length=16,
        choices=Plan.choices,
        default=Plan.FREE,
        db_index=True,
    )
    plan_expires_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    # A new subscriber receives only predictions created after subscription.
    start_after_snapshot_id = models.PositiveBigIntegerField(default=0)

    subscribed_at = models.DateTimeField(auto_now_add=True)
    last_seen_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return (
            f"{self.telegram_user_id} "
            f"{self.username or self.first_name} "
            f"active={self.is_active}"
        )


class MagicscoreTelegramUserEvent(models.Model):
    """Durable product activity from the customer-facing Telegram bot."""

    subscriber = models.ForeignKey(
        "MagicscoreTelegramSubscriber", on_delete=models.CASCADE,
        related_name="user_events",
    )
    event_type = models.CharField(max_length=64)
    source = models.CharField(max_length=128, blank=True, default="")
    campaign = models.CharField(max_length=128, blank=True, default="")
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=["event_type", "created_at"], name="mstg_evt_type_created_idx"),
            models.Index(fields=["subscriber", "created_at"], name="mstg_evt_sub_created_idx"),
            models.Index(fields=["source"], name="mstg_evt_source_idx"),
            models.Index(fields=["campaign"], name="mstg_evt_campaign_idx"),
        ]


class MagicscoreTelegramDelivery(models.Model):
    """Per-subscriber delivery state for one prospective snapshot."""

    subscriber = models.ForeignKey(
        "MagicscoreTelegramSubscriber",
        on_delete=models.CASCADE,
        related_name="deliveries",
    )
    snapshot = models.ForeignKey(
        "MagicscorePredictionSnapshot",
        on_delete=models.CASCADE,
        related_name="telegram_deliveries",
    )

    prediction_sent_at = models.DateTimeField(null=True, blank=True)
    # NULL denotes a historical send without a durable snapshot.
    plan_at_send = models.CharField(max_length=16, null=True, blank=True)
    access_at_send = models.CharField(max_length=24, null=True, blank=True)
    predicted_outcome_odds_at_send = models.FloatField(null=True, blank=True)

    # Telegram message containing the prediction.
    # Several deliveries may share one message because predictions
    # are sent in chunks.
    prediction_message_id = models.BigIntegerField(
        null=True,
        blank=True,
    )

    result_sent_at = models.DateTimeField(null=True, blank=True)
    result_message_id = models.BigIntegerField(null=True, blank=True)
    result_reply_to_message_id = models.BigIntegerField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("subscriber", "snapshot"),
                name="unique_magicscore_telegram_delivery",
            ),
        ]

    def __str__(self):
        return (
            f"subscriber={self.subscriber_id} "
            f"snapshot={self.snapshot_id}"
        )


class MagicscoreTelegramDailyReportDelivery(models.Model):
    """Exactly-once daily Official Picks report per subscriber."""

    subscriber = models.ForeignKey(
        "MagicscoreTelegramSubscriber",
        on_delete=models.CASCADE,
        related_name="daily_report_deliveries",
    )

    report_date = models.DateField(
        db_index=True,
    )

    sent_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=(
                    "subscriber",
                    "report_date",
                ),
                name=(
                    "unique_magicscore_daily_report_delivery"
                ),
            ),
        ]

    def __str__(self):
        return (
            f"subscriber={self.subscriber_id} "
            f"date={self.report_date} "
            f"sent={bool(self.sent_at)}"
        )


class MagicscoreTelegramBotState(models.Model):
    """Persistent Telegram update offset for the predictions bot."""

    name = models.CharField(max_length=64, unique=True)
    last_update_id = models.BigIntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.name}: {self.last_update_id}"


class MagicscoreTelegramSubscription(models.Model):
    """Current Telegram Stars subscription state for a subscriber."""

    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        CANCELED = "canceled", "Canceled"
        FAILED = "failed", "Failed"
        EXPIRED = "expired", "Expired"

    subscriber = models.OneToOneField(
        "MagicscoreTelegramSubscriber",
        on_delete=models.CASCADE,
        related_name="stars_subscription",
    )

    plan = models.CharField(
        max_length=16,
        choices=MagicscoreTelegramSubscriber.Plan.choices,
    )

    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.ACTIVE,
        db_index=True,
    )

    stars_amount = models.PositiveIntegerField()
    invoice_payload = models.CharField(max_length=255)

    initial_charge_id = models.CharField(
        max_length=255,
        blank=True,
        default="",
    )
    latest_charge_id = models.CharField(
        max_length=255,
        blank=True,
        default="",
    )

    current_period_end = models.DateTimeField(
        null=True,
        blank=True,
    )

    auto_renew = models.BooleanField(default=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)


class MagicscoreTelegramPayment(models.Model):
    """Immutable successful Telegram Stars payment record."""

    subscriber = models.ForeignKey(
        "MagicscoreTelegramSubscriber",
        on_delete=models.CASCADE,
        related_name="stars_payments",
    )

    plan = models.CharField(
        max_length=16,
        choices=MagicscoreTelegramSubscriber.Plan.choices,
    )

    stars_amount = models.PositiveIntegerField()
    currency = models.CharField(max_length=8, default="XTR")

    invoice_payload = models.CharField(max_length=255)

    telegram_payment_charge_id = models.CharField(
        max_length=255,
        unique=True,
    )

    subscription_expiration_date = models.DateTimeField(
        null=True,
        blank=True,
    )

    is_recurring = models.BooleanField(default=False)
    is_first_recurring = models.BooleanField(default=False)

    paid_at = models.DateTimeField(auto_now_add=True)


class MagicscoreTelegramInboundMessage(models.Model):
    """Idempotency guard for incoming Telegram messages."""

    bot_name = models.CharField(
        max_length=64,
        default="magicscore_predictions_bot",
    )
    chat_id = models.BigIntegerField()
    message_id = models.BigIntegerField()
    update_id = models.BigIntegerField(null=True, blank=True)
    processed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("bot_name", "chat_id", "message_id"),
                name="uniq_magicscore_tg_inbound_message",
            ),
        ]


class MagicscoreTelegramInboundCallback(models.Model):
    """Idempotency guard for Telegram callback queries."""

    bot_name = models.CharField(
        max_length=64,
        default="magicscore_predictions_bot",
    )
    callback_query_id = models.CharField(max_length=255)
    telegram_user_id = models.BigIntegerField(null=True, blank=True)
    callback_data = models.CharField(max_length=255, blank=True, default="")
    received_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("bot_name", "callback_query_id"),
                name="uniq_magicscore_tg_callback",
            ),
        ]



class OfficialPick(models.Model):
    """
    User-facing Magicscore prediction selected prospectively.

    An OfficialPick is intentionally separate from the full prediction stream.
    Values required for historical audit are frozen at selection time.
    """

    SELECTION_VERSION_V1 = "official_1x2_v1"


    SELECTION_VERSION_V2 = "official_1x2_v2"
    OUTCOME_CHOICES = (
        ("H", "Home"),
        ("D", "Draw"),
        ("A", "Away"),
    )

    match = models.ForeignKey(
        "football.Match",
        on_delete=models.PROTECT,
        related_name="official_magicscore_picks",
    )

    prediction_snapshot = models.ForeignKey(
        "predictions.MagicscorePredictionSnapshot",
        on_delete=models.PROTECT,
        related_name="official_picks",
    )

    odds_snapshot = models.ForeignKey(
        "predictions.ApiFootballOddsSnapshot",
        on_delete=models.PROTECT,
        related_name="official_picks",
    )

    selection_version = models.CharField(
        max_length=64,
        default=SELECTION_VERSION_V1,
        db_index=True,
    )

    selected_outcome = models.CharField(
        max_length=1,
        choices=OUTCOME_CHOICES,
    )

    model_probability = models.FloatField()
    bookmaker_odds = models.FloatField()
    market_fair_probability = models.FloatField()
    edge = models.FloatField()

    bookmaker_count = models.PositiveIntegerField()

    min_odds = models.FloatField(default=1.40)
    max_odds_age_hours = models.FloatField(default=24.0)

    selected_at = models.DateTimeField(
        default=timezone.now,
        db_index=True,
    )

    metadata = models.JSONField(
        default=dict,
        blank=True,
    )

    class Meta:
        ordering = ("-selected_at",)
        constraints = [
            models.UniqueConstraint(
                fields=("match", "selection_version"),
                name="unique_official_pick_match_version",
            ),
            models.UniqueConstraint(
                fields=("prediction_snapshot", "selection_version"),
                name="unique_official_pick_snapshot_version",
            ),
            models.CheckConstraint(
                condition=models.Q(bookmaker_odds__gte=1.0),
                name="official_pick_valid_odds",
            ),
            models.CheckConstraint(
                condition=models.Q(model_probability__gte=0.0)
                & models.Q(model_probability__lte=1.0),
                name="official_pick_valid_model_probability",
            ),
            models.CheckConstraint(
                condition=models.Q(market_fair_probability__gte=0.0)
                & models.Q(market_fair_probability__lte=1.0),
                name="official_pick_valid_market_probability",
            ),
            models.CheckConstraint(
                condition=models.Q(edge__gt=0.0),
                name="official_pick_positive_edge",
            ),
        ]

    def __str__(self):
        return (
            f"OfficialPick(match={self.match_id}, "
            f"outcome={self.selected_outcome}, "
            f"odds={self.bookmaker_odds:.2f})"
        )



class MagicscoreSingleShadowPick(models.Model):
    """
    Frozen prospective single-selection experiment.

    This model is deliberately isolated from OfficialPick and all
    user-facing delivery. A qualifying single is frozen independently
    of whether it later finds another leg for an express.
    """

    OUTCOME_CHOICES = (
        ("H", "Home"),
        ("D", "Draw"),
        ("A", "Away"),
    )

    match = models.ForeignKey(
        "football.Match",
        on_delete=models.PROTECT,
        related_name="magicscore_single_shadow_picks",
    )

    prediction_snapshot = models.ForeignKey(
        "predictions.MagicscorePredictionSnapshot",
        on_delete=models.PROTECT,
        related_name="single_shadow_picks",
    )

    odds_snapshot = models.ForeignKey(
        "predictions.ApiFootballOddsSnapshot",
        on_delete=models.PROTECT,
        related_name="single_shadow_picks",
    )

    selection_version = models.CharField(
        max_length=96,
        db_index=True,
    )

    selected_outcome = models.CharField(
        max_length=1,
        choices=OUTCOME_CHOICES,
    )

    confidence = models.FloatField()

    model_probability = models.FloatField()
    bookmaker_odds = models.FloatField()
    market_fair_probability = models.FloatField()

    edge = models.FloatField()
    expected_value = models.FloatField()

    model_draw_probability = models.FloatField()
    market_draw_probability = models.FloatField()
    market_minus_model_draw = models.FloatField()

    bookmaker_count = models.PositiveIntegerField()

    qualified_at = models.DateTimeField(
        default=timezone.now,
        db_index=True,
    )

    metadata = models.JSONField(
        default=dict,
        blank=True,
    )

    class Meta:
        ordering = ("-qualified_at",)
        constraints = [
            models.UniqueConstraint(
                fields=("match", "selection_version"),
                name="unique_single_shadow_match_version",
            ),
            models.UniqueConstraint(
                fields=(
                    "prediction_snapshot",
                    "selection_version",
                ),
                name="unique_single_shadow_snapshot_version",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    bookmaker_odds__gt=1.0
                ),
                name="single_shadow_valid_odds",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    confidence__gte=0.0
                )
                & models.Q(
                    confidence__lte=1.0
                ),
                name="single_shadow_valid_confidence",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    model_probability__gte=0.0
                )
                & models.Q(
                    model_probability__lte=1.0
                ),
                name="single_shadow_valid_model_probability",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    market_fair_probability__gte=0.0
                )
                & models.Q(
                    market_fair_probability__lte=1.0
                ),
                name="single_shadow_valid_market_probability",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    model_draw_probability__gte=0.0
                )
                & models.Q(
                    model_draw_probability__lte=1.0
                ),
                name="single_shadow_valid_model_draw",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    market_draw_probability__gte=0.0
                )
                & models.Q(
                    market_draw_probability__lte=1.0
                ),
                name="single_shadow_valid_market_draw",
            ),
        ]

    def __str__(self):
        return (
            f"SingleShadowPick("
            f"{self.selection_version}, "
            f"match={self.match_id}, "
            f"{self.selected_outcome}@"
            f"{self.bookmaker_odds:.2f})"
        )


class MagicscoreExpressPick(models.Model):
    """
    Prospectively selected Magicscore accumulator/express.

    v1 contains exactly two legs from different matches.
    """

    SELECTION_VERSION_V1 = "express_1x2_v1"

    selection_version = models.CharField(
        max_length=64,
        default=SELECTION_VERSION_V1,
        db_index=True,
    )

    fingerprint = models.CharField(
        max_length=128,
        unique=True,
    )

    leg_count = models.PositiveSmallIntegerField(
        default=2,
    )

    combined_odds = models.FloatField()
    combined_model_probability = models.FloatField()
    combined_expected_value = models.FloatField()

    selected_at = models.DateTimeField(
        default=timezone.now,
        db_index=True,
    )

    metadata = models.JSONField(
        default=dict,
        blank=True,
    )

    class Meta:
        ordering = ("-selected_at",)
        constraints = [
            models.CheckConstraint(
                condition=models.Q(leg_count__gte=2),
                name="express_pick_min_two_legs",
            ),
            models.CheckConstraint(
                condition=models.Q(combined_odds__gt=1.0),
                name="express_pick_valid_combined_odds",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    combined_model_probability__gte=0.0
                )
                & models.Q(
                    combined_model_probability__lte=1.0
                ),
                name="express_pick_valid_probability",
            ),
        ]

    def __str__(self):
        return (
            f"ExpressPick({self.pk}, "
            f"legs={self.leg_count}, "
            f"odds={self.combined_odds:.2f})"
        )


class MagicscoreExpressLeg(models.Model):
    """
    Frozen auditable leg belonging to one Magicscore express.
    """

    SELECTION_VERSION_V1 = "express_1x2_v1"

    express_pick = models.ForeignKey(
        "predictions.MagicscoreExpressPick",
        on_delete=models.CASCADE,
        related_name="legs",
    )

    position = models.PositiveSmallIntegerField()

    selection_version = models.CharField(
        max_length=64,
        default=SELECTION_VERSION_V1,
        db_index=True,
    )

    match = models.ForeignKey(
        "football.Match",
        on_delete=models.PROTECT,
        related_name="magicscore_express_legs",
    )

    prediction_snapshot = models.ForeignKey(
        "predictions.MagicscorePredictionSnapshot",
        on_delete=models.PROTECT,
        related_name="express_legs",
    )

    odds_snapshot = models.ForeignKey(
        "predictions.ApiFootballOddsSnapshot",
        on_delete=models.PROTECT,
        related_name="express_legs",
    )

    selected_outcome = models.CharField(
        max_length=1,
        choices=(
            ("H", "Home"),
            ("D", "Draw"),
            ("A", "Away"),
        ),
    )

    model_probability = models.FloatField()
    bookmaker_odds = models.FloatField()
    market_fair_probability = models.FloatField()

    edge = models.FloatField()
    expected_value = models.FloatField()

    bookmaker_count = models.PositiveIntegerField()

    metadata = models.JSONField(
        default=dict,
        blank=True,
    )

    class Meta:
        ordering = ("express_pick_id", "position")
        constraints = [
            models.UniqueConstraint(
                fields=("express_pick", "position"),
                name="unique_express_leg_position",
            ),
            models.UniqueConstraint(
                fields=("express_pick", "match"),
                name="unique_express_leg_match",
            ),
            models.UniqueConstraint(
                fields=(
                    "prediction_snapshot",
                    "selection_version",
                ),
                name="unique_express_snapshot_version",
            ),
            models.CheckConstraint(
                condition=models.Q(bookmaker_odds__gt=1.0),
                name="express_leg_valid_odds",
            ),
        ]

    def __str__(self):
        return (
            f"ExpressLeg({self.match_id}, "
            f"{self.selected_outcome}@"
            f"{self.bookmaker_odds:.2f})"
        )
