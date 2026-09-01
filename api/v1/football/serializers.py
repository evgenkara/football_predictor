from copy import deepcopy

from rest_framework import serializers

from football.application.matches import PUBLIC_MATCH_STATUSES, normalize_public_status
from football.models import Match, MatchStatistics, Season, Team, Tournament
from predictions.models import PredictionSnapshot


PUBLIC_PREDICTION_VERSION = "predictions.v1"


class TeamSerializer(serializers.ModelSerializer):
    class Meta:
        model = Team
        fields = ("id", "name", "slug", "short_name", "country_code", "gender")
        read_only_fields = fields


class TournamentSerializer(serializers.ModelSerializer):
    class Meta:
        model = Tournament
        fields = ("id", "name", "slug", "country_code")
        read_only_fields = fields


class TournamentSummarySerializer(serializers.ModelSerializer):
    class Meta:
        model = Tournament
        fields = ("id", "name")
        read_only_fields = fields


class SeasonSerializer(serializers.ModelSerializer):
    tournament_id = serializers.IntegerField(read_only=True)
    tournament = TournamentSummarySerializer(read_only=True)

    class Meta:
        model = Season
        fields = ("id", "name", "tournament_id", "tournament")
        read_only_fields = fields


class MatchQuerySerializer(serializers.Serializer):
    date = serializers.DateField(required=False)
    tournament = serializers.IntegerField(required=False)
    team = serializers.IntegerField(required=False)
    status = serializers.ChoiceField(required=False, choices=PUBLIC_MATCH_STATUSES)


class MatchTeamSummarySerializer(serializers.ModelSerializer):
    class Meta:
        model = Team
        fields = ("id", "name", "short_name")
        read_only_fields = fields


class MatchTournamentSummarySerializer(serializers.ModelSerializer):
    class Meta:
        model = Tournament
        fields = ("id", "name", "country_code")
        read_only_fields = fields


class MatchSeasonSummarySerializer(serializers.ModelSerializer):
    class Meta:
        model = Season
        fields = ("id", "name")
        read_only_fields = fields


class MatchSerializer(serializers.ModelSerializer):
    kickoff_at = serializers.DateTimeField(source="start_timestamp", read_only=True)
    status = serializers.SerializerMethodField()
    home_team = MatchTeamSummarySerializer(read_only=True)
    away_team = MatchTeamSummarySerializer(read_only=True)
    tournament = MatchTournamentSummarySerializer(read_only=True)
    season = MatchSeasonSummarySerializer(read_only=True)
    score = serializers.SerializerMethodField()

    class Meta:
        model = Match
        fields = (
            "id",
            "kickoff_at",
            "status",
            "home_team",
            "away_team",
            "tournament",
            "season",
            "score",
        )
        read_only_fields = fields

    def get_status(self, obj):
        return normalize_public_status(obj.status)

    def get_score(self, obj):
        return {"home": obj.home_score, "away": obj.away_score}


class MatchStatisticsSerializer(serializers.ModelSerializer):
    class Meta:
        model = MatchStatistics
        fields = ()

    def to_representation(self, instance):
        return {
            "expected_goals": {
                "home": instance.home_xg,
                "away": instance.away_xg,
            },
            "shots": {
                "total": {"home": instance.home_shots, "away": instance.away_shots},
                "on_target": {
                    "home": instance.home_shots_on_goal,
                    "away": instance.away_shots_on_goal,
                },
                "off_target": {
                    "home": instance.home_shots_off_goal,
                    "away": instance.away_shots_off_goal,
                },
                "blocked": {
                    "home": instance.home_blocked_shots,
                    "away": instance.away_blocked_shots,
                },
                "inside_box": {
                    "home": instance.home_shots_inside_box,
                    "away": instance.away_shots_inside_box,
                },
                "outside_box": {
                    "home": instance.home_shots_outside_box,
                    "away": instance.away_shots_outside_box,
                },
            },
            "possession": {
                "home": instance.home_possession,
                "away": instance.away_possession,
            },
            "corners": {"home": instance.home_corners, "away": instance.away_corners},
            "offsides": {
                "home": instance.home_offsides,
                "away": instance.away_offsides,
            },
            "fouls": {"home": instance.home_fouls, "away": instance.away_fouls},
            "cards": {
                "yellow": {
                    "home": instance.home_yellow_cards,
                    "away": instance.away_yellow_cards,
                },
                "red": {
                    "home": instance.home_red_cards,
                    "away": instance.away_red_cards,
                },
            },
            "goalkeeping": {
                "saves": {
                    "home": instance.home_goalkeeper_saves,
                    "away": instance.away_goalkeeper_saves,
                },
                "goals_prevented": {
                    "home": instance.home_goals_prevented,
                    "away": instance.away_goals_prevented,
                },
            },
            "passing": {
                "total": {"home": instance.home_passes, "away": instance.away_passes},
                "accurate": {
                    "home": instance.home_passes_accurate,
                    "away": instance.away_passes_accurate,
                },
                "accuracy_percent": {
                    "home": instance.home_passes_pct,
                    "away": instance.away_passes_pct,
                },
            },
        }


class MatchStatisticsResponseSerializer(serializers.Serializer):
    match_id = serializers.IntegerField(read_only=True)
    available = serializers.BooleanField(read_only=True)
    statistics = MatchStatisticsSerializer(read_only=True, allow_null=True)


class PredictionSerializer(serializers.ModelSerializer):
    version = serializers.SerializerMethodField()
    markets = serializers.SerializerMethodField()

    class Meta:
        model = PredictionSnapshot
        fields = ("version", "markets")
        read_only_fields = fields

    def get_version(self, obj):
        return PUBLIC_PREDICTION_VERSION

    def get_markets(self, obj):
        return deepcopy(obj.markets)


class MatchPredictionResponseSerializer(serializers.Serializer):
    match_id = serializers.IntegerField(read_only=True)
    available = serializers.BooleanField(read_only=True)
    generated_at = serializers.DateTimeField(read_only=True)
    prediction = PredictionSerializer(read_only=True, allow_null=True)
