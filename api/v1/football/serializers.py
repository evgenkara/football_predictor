from rest_framework import serializers

from football.application.matches import PUBLIC_MATCH_STATUSES, normalize_public_status
from football.models import Match, Season, Team, Tournament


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
