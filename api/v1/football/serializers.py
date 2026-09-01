from rest_framework import serializers

from football.models import Season, Team, Tournament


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
