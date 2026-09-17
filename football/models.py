from django.db import models


class TimeStampedModel(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class Team(TimeStampedModel):
    sofascore_id = models.PositiveBigIntegerField(
        unique=True,
        db_index=True,
        null=True,
        blank=True,
    )

    name = models.CharField(max_length=255)
    slug = models.CharField(
        max_length=255,
        blank=True,
    )
    short_name = models.CharField(
        max_length=255,
        blank=True,
    )

    country_code = models.CharField(
        max_length=3,
        blank=True,
    )

    gender = models.CharField(
        max_length=20,
        blank=True,
    )

    raw_data = models.JSONField(
        default=dict,
        blank=True,
    )

    def __str__(self):
        return self.name


class Tournament(TimeStampedModel):
    sofascore_id = models.PositiveBigIntegerField(
        unique=True,
        db_index=True,
        null=True,
        blank=True,
    )

    name = models.CharField(max_length=255)

    slug = models.CharField(
        max_length=255,
        blank=True,
    )

    country_code = models.CharField(
        max_length=3,
        blank=True,
    )

    raw_data = models.JSONField(
        default=dict,
        blank=True,
    )

    def __str__(self):
        return self.name


class Season(TimeStampedModel):
    sofascore_id = models.PositiveBigIntegerField(
        unique=True,
        db_index=True,
        null=True,
        blank=True,
    )

    tournament = models.ForeignKey(
        Tournament,
        on_delete=models.CASCADE,
        related_name="seasons",
    )

    name = models.CharField(max_length=255)

    raw_data = models.JSONField(
        default=dict,
        blank=True,
    )

    def __str__(self):
        return f"{self.tournament.name} — {self.name}"


class Match(TimeStampedModel):
    sofascore_id = models.PositiveBigIntegerField(
        unique=True,
        db_index=True,
        null=True,
        blank=True,
    )

    home_team = models.ForeignKey(
        Team,
        on_delete=models.PROTECT,
        related_name="home_matches",
    )

    away_team = models.ForeignKey(
        Team,
        on_delete=models.PROTECT,
        related_name="away_matches",
    )

    tournament = models.ForeignKey(
        Tournament,
        on_delete=models.PROTECT,
        related_name="matches",
    )

    season = models.ForeignKey(
        Season,
        on_delete=models.PROTECT,
        related_name="matches",
    )

    start_timestamp = models.DateTimeField(
        db_index=True,
    )

    status = models.CharField(
        max_length=50,
        blank=True,
    )

    home_score = models.IntegerField(
        null=True,
        blank=True,
    )

    away_score = models.IntegerField(
        null=True,
        blank=True,
    )

    raw_data = models.JSONField(
        default=dict,
        blank=True,
    )

    class Meta:
        indexes = [
            models.Index(
                fields=[
                    "home_team",
                    "start_timestamp",
                ]
            ),
            models.Index(
                fields=[
                    "away_team",
                    "start_timestamp",
                ]
            ),
            models.Index(
                fields=[
                    "tournament",
                    "season",
                    "start_timestamp",
                ]
            ),
        ]
        ordering = ["-start_timestamp"]

    def __str__(self):
        return (
            f"{self.home_team.name} - "
            f"{self.away_team.name}"
        )

class ExternalProvider(models.TextChoices):
    SOFASCORE = "sofascore", "SofaScore"
    API_FOOTBALL = "api_football", "API-Football"
    ODDSPAPI = "oddspapi", "OddsPapi"
    SPORTMONKS = "sportmonks", "Sportmonks"


class RawMatchData(TimeStampedModel):


    class NormalizationStatus(models.TextChoices):
        PENDING = "pending", "Pending"
        SUCCESS = "success", "Success"
        EMPTY = "empty", "Empty"
        ERROR = "error", "Error"

    class DataType(models.TextChoices):
        FIXTURE = "fixture", "Fixture"
        EVENT = "event", "Event"
        STATISTICS = "statistics", "Statistics"
        LINEUPS = "lineups", "Lineups"
        PLAYERS = "players", "Players"
        INCIDENTS = "incidents", "Incidents"

    normalization_status = models.CharField(
        max_length=20,
        choices=NormalizationStatus.choices,
        default=NormalizationStatus.PENDING,
        db_index=True,
    )

    normalization_attempts = models.PositiveIntegerField(
        default=0,
    )

    normalization_error = models.TextField(
        blank=True,
    )

    normalized_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    match = models.ForeignKey(
        Match,
        on_delete=models.CASCADE,
        related_name="raw_data_items",
    )

    provider = models.CharField(
        max_length=32,
        choices=ExternalProvider.choices,
        default=ExternalProvider.SOFASCORE,
        db_index=True,
    )

    data_type = models.CharField(
        max_length=20,
        choices=DataType.choices,
    )

    data = models.JSONField()

    fetched_at = models.DateTimeField(
        auto_now=True,
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=[
                    "match",
                    "provider",
                    "data_type",
                ],
                name=(
                    "unique_match_provider_data_type"
                ),
            ),
        ]

        indexes = [
            models.Index(
                fields=[
                    "match",
                    "provider",
                    "data_type",
                ]
            ),
        ]

    def __str__(self):
        return (
            f"{self.match} — "
            f"{self.provider} — "
            f"{self.data_type}"
        )

class MatchStatistics(TimeStampedModel):
    """
    Normalized full-time team statistics for one match/provider.

    RawMatchData remains the source of truth.
    This model is optimized for feature building and ML.
    """

    match = models.ForeignKey(
        Match,
        on_delete=models.CASCADE,
        related_name="normalized_statistics",
    )

    provider = models.CharField(
        max_length=32,
        choices=ExternalProvider.choices,
        db_index=True,
    )

    raw_source = models.OneToOneField(
        RawMatchData,
        on_delete=models.CASCADE,
        related_name="normalized_statistics",
    )

    # -------------------------------------------------
    # EXPECTED GOALS
    # -------------------------------------------------

    home_xg = models.FloatField(
        null=True,
        blank=True,
    )

    away_xg = models.FloatField(
        null=True,
        blank=True,
    )

    # -------------------------------------------------
    # SHOTS
    # -------------------------------------------------

    home_shots = models.IntegerField(
        null=True,
        blank=True,
    )

    away_shots = models.IntegerField(
        null=True,
        blank=True,
    )

    home_shots_on_goal = models.IntegerField(
        null=True,
        blank=True,
    )

    away_shots_on_goal = models.IntegerField(
        null=True,
        blank=True,
    )

    home_shots_off_goal = models.IntegerField(
        null=True,
        blank=True,
    )

    away_shots_off_goal = models.IntegerField(
        null=True,
        blank=True,
    )

    home_blocked_shots = models.IntegerField(
        null=True,
        blank=True,
    )

    away_blocked_shots = models.IntegerField(
        null=True,
        blank=True,
    )

    home_shots_inside_box = models.IntegerField(
        null=True,
        blank=True,
    )

    away_shots_inside_box = models.IntegerField(
        null=True,
        blank=True,
    )

    home_shots_outside_box = models.IntegerField(
        null=True,
        blank=True,
    )

    away_shots_outside_box = models.IntegerField(
        null=True,
        blank=True,
    )

    # -------------------------------------------------
    # MATCH CONTROL
    # -------------------------------------------------

    home_possession = models.FloatField(
        null=True,
        blank=True,
    )

    away_possession = models.FloatField(
        null=True,
        blank=True,
    )

    home_corners = models.IntegerField(
        null=True,
        blank=True,
    )

    away_corners = models.IntegerField(
        null=True,
        blank=True,
    )

    home_offsides = models.IntegerField(
        null=True,
        blank=True,
    )

    away_offsides = models.IntegerField(
        null=True,
        blank=True,
    )

    home_fouls = models.IntegerField(
        null=True,
        blank=True,
    )

    away_fouls = models.IntegerField(
        null=True,
        blank=True,
    )

    # -------------------------------------------------
    # CARDS
    # -------------------------------------------------

    home_yellow_cards = models.IntegerField(
        null=True,
        blank=True,
    )

    away_yellow_cards = models.IntegerField(
        null=True,
        blank=True,
    )

    home_red_cards = models.IntegerField(
        null=True,
        blank=True,
    )

    away_red_cards = models.IntegerField(
        null=True,
        blank=True,
    )

    # -------------------------------------------------
    # GOALKEEPING
    # -------------------------------------------------

    home_goalkeeper_saves = models.IntegerField(
        null=True,
        blank=True,
    )

    away_goalkeeper_saves = models.IntegerField(
        null=True,
        blank=True,
    )

    home_goals_prevented = models.FloatField(
        null=True,
        blank=True,
    )

    away_goals_prevented = models.FloatField(
        null=True,
        blank=True,
    )

    # -------------------------------------------------
    # PASSING
    # -------------------------------------------------

    home_passes = models.IntegerField(
        null=True,
        blank=True,
    )

    away_passes = models.IntegerField(
        null=True,
        blank=True,
    )

    home_passes_accurate = models.IntegerField(
        null=True,
        blank=True,
    )

    away_passes_accurate = models.IntegerField(
        null=True,
        blank=True,
    )

    home_passes_pct = models.FloatField(
        null=True,
        blank=True,
    )

    away_passes_pct = models.FloatField(
        null=True,
        blank=True,
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=[
                    "match",
                    "provider",
                ],
                name=(
                    "unique_normalized_stats_"
                    "match_provider"
                ),
            ),
        ]

        indexes = [
            models.Index(
                fields=[
                    "provider",
                    "match",
                ]
            ),
            models.Index(
                fields=[
                    "provider",
                    "home_xg",
                ]
            ),
            models.Index(
                fields=[
                    "provider",
                    "away_xg",
                ]
            ),
        ]

    def __str__(self):
        return (
            f"{self.match} — "
            f"{self.provider} statistics"
        )


class ExternalTeamId(models.Model):

    team = models.ForeignKey(
        Team,
        on_delete=models.CASCADE,
        related_name="external_ids",
    )

    provider = models.CharField(
        max_length=32,
        choices=ExternalProvider.choices,
    )

    external_id = models.CharField(
        max_length=128,
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=[
                    "provider",
                    "external_id",
                ],
                name=(
                    "unique_external_team_id"
                ),
            ),
            models.UniqueConstraint(
                fields=[
                    "team",
                    "provider",
                ],
                name=(
                    "unique_team_provider"
                ),
            ),
        ]

    def __str__(self):
        return (
            f"{self.provider}:"
            f"{self.external_id} -> "
            f"{self.team}"
        )


class ExternalTournamentId(models.Model):

    tournament = models.ForeignKey(
        Tournament,
        on_delete=models.CASCADE,
        related_name="external_ids",
    )

    provider = models.CharField(
        max_length=32,
        choices=ExternalProvider.choices,
    )

    external_id = models.CharField(
        max_length=128,
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=[
                    "provider",
                    "external_id",
                ],
                name=(
                    "unique_external_tournament_id"
                ),
            ),
            models.UniqueConstraint(
                fields=[
                    "tournament",
                    "provider",
                ],
                name=(
                    "unique_tournament_provider"
                ),
            ),
        ]

    def __str__(self):
        return (
            f"{self.provider}:"
            f"{self.external_id} -> "
            f"{self.tournament}"
        )


class ExternalSeasonId(models.Model):

    season = models.ForeignKey(
        Season,
        on_delete=models.CASCADE,
        related_name="external_ids",
    )

    provider = models.CharField(
        max_length=32,
        choices=ExternalProvider.choices,
    )

    external_id = models.CharField(
        max_length=128,
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=[
                    "provider",
                    "external_id",
                ],
                name=(
                    "unique_external_season_id"
                ),
            ),
            models.UniqueConstraint(
                fields=[
                    "season",
                    "provider",
                ],
                name=(
                    "unique_season_provider"
                ),
            ),
        ]

    def __str__(self):
        return (
            f"{self.provider}:"
            f"{self.external_id} -> "
            f"{self.season}"
        )


class ExternalMatchId(models.Model):

    match = models.ForeignKey(
        Match,
        on_delete=models.CASCADE,
        related_name="external_ids",
    )

    provider = models.CharField(
        max_length=32,
        choices=ExternalProvider.choices,
    )

    external_id = models.CharField(
        max_length=128,
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=[
                    "provider",
                    "external_id",
                ],
                name=(
                    "unique_external_match_id"
                ),
            ),

        ]

        indexes = [
            models.Index(
                fields=[
                    "provider",
                    "external_id",
                ]
            ),
        ]

    def __str__(self):
        return (
            f"{self.provider}:"
            f"{self.external_id} -> "
            f"{self.match}"
        )


class TournamentStandings(TimeStampedModel):
    """
    Latest provider standings for one canonical tournament/season.

    This is product/reference data, not per-match RawMatchData.
    """

    tournament = models.ForeignKey(
        Tournament,
        on_delete=models.CASCADE,
        related_name="standings_rows",
    )

    season = models.ForeignKey(
        Season,
        on_delete=models.CASCADE,
        related_name="standings_rows",
    )

    provider = models.CharField(
        max_length=32,
        choices=ExternalProvider.choices,
        default=ExternalProvider.API_FOOTBALL,
        db_index=True,
    )

    league_external_id = models.CharField(
        max_length=64,
        blank=True,
    )

    season_external_id = models.CharField(
        max_length=64,
        blank=True,
    )

    data = models.JSONField(
        default=dict,
        blank=True,
    )

    fetched_at = models.DateTimeField(
        db_index=True,
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=[
                    "tournament",
                    "season",
                    "provider",
                ],
                name=(
                    "uniq_tournament_season_"
                    "standings_provider"
                ),
            ),
        ]

        indexes = [
            models.Index(
                fields=[
                    "provider",
                    "fetched_at",
                ],
            ),
        ]

    def __str__(self):
        return (
            f"{self.tournament} / "
            f"{self.season} / "
            f"{self.provider}"
        )

