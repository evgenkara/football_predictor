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


class RawMatchData(TimeStampedModel):
    class DataType(models.TextChoices):
        EVENT = "event", "Event"
        STATISTICS = "statistics", "Statistics"
        LINEUPS = "lineups", "Lineups"
        INCIDENTS = "incidents", "Incidents"

    match = models.ForeignKey(
        Match,
        on_delete=models.CASCADE,
        related_name="raw_data_items",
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
                    "data_type",
                ],
                name="unique_match_data_type",
            ),
        ]
        indexes = [
            models.Index(
                fields=[
                    "match",
                    "data_type",
                ]
            ),
        ]

    def __str__(self):
        return (
            f"{self.match} — "
            f"{self.data_type}"
        )