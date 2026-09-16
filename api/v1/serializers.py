import os

from rest_framework import serializers

from football.models import Match


MODEL_VERSION = "magicscore_1x2_v0.9.1"
SNAPSHOT_LABEL = "PROSPECTIVE"

PUBLIC_BASE_URL = os.getenv(
    "MAGICSCORE_PUBLIC_BASE_URL",
    "https://magicscore.pro",
).rstrip("/")


OUTCOME_LABELS = {
    "H": "1",
    "D": "X",
    "A": "2",
}


class MatchSerializer(serializers.ModelSerializer):
    kickoff = serializers.DateTimeField(
        source="start_timestamp"
    )

    home_team = serializers.SerializerMethodField()
    away_team = serializers.SerializerMethodField()
    tournament = serializers.SerializerMethodField()
    season = serializers.SerializerMethodField()

    score = serializers.SerializerMethodField()
    prediction = serializers.SerializerMethodField()
    web_url = serializers.SerializerMethodField()

    class Meta:
        model = Match
        fields = (
            "id",
            "kickoff",
            "status",
            "home_team",
            "away_team",
            "tournament",
            "season",
            "score",
            "prediction",
            "web_url",
        )

    def get_home_team(self, obj):
        team = obj.home_team

        return {
            "id": team.id,
            "name": team.name,
            "short_name": team.short_name,
            "country_code": team.country_code,
            "gender": team.gender,
        }

    def get_away_team(self, obj):
        team = obj.away_team

        return {
            "id": team.id,
            "name": team.name,
            "short_name": team.short_name,
            "country_code": team.country_code,
            "gender": team.gender,
        }

    def get_tournament(self, obj):
        tournament = obj.tournament

        return {
            "id": tournament.id,
            "name": tournament.name,
            "country_code": tournament.country_code,
        }

    def get_season(self, obj):
        return {
            "id": obj.season.id,
            "name": obj.season.name,
        }

    def get_score(self, obj):
        return {
            "home": obj.home_score,
            "away": obj.away_score,
        }

    def get_prediction(self, obj):
        snapshots = getattr(
            obj,
            "_api_predictions",
            None,
        )

        if snapshots is not None:
            snapshot = snapshots[0] if snapshots else None
        else:
            snapshot = (
                obj.magicscore_prediction_snapshots
                .filter(
                    model_version=MODEL_VERSION,
                    snapshot_label=SNAPSHOT_LABEL,
                )
                .order_by("-generated_at")
                .first()
            )

        if snapshot is None:
            return None

        data = {
            "model_version": snapshot.model_version,
            "snapshot_label": snapshot.snapshot_label,
            "generated_at": snapshot.generated_at,

            "outcome": snapshot.predicted_outcome,
            "label": OUTCOME_LABELS.get(
                snapshot.predicted_outcome,
                snapshot.predicted_outcome,
            ),

            "confidence": snapshot.confidence,
            "high_confidence": snapshot.high_confidence,

            "probabilities": {
                "home": snapshot.p_home,
                "draw": snapshot.p_draw,
                "away": snapshot.p_away,
            },

            "settled": snapshot.settled,
            "settlement_status": snapshot.settlement_status,
        }

        if snapshot.settled:
            data["result"] = {
                "actual_outcome": snapshot.actual_outcome,
                "correct": snapshot.correct,
                "home_score": snapshot.home_score,
                "away_score": snapshot.away_score,
            }

        return data

    def get_web_url(self, obj):
        return (
            f"{PUBLIC_BASE_URL}/match/{obj.id}/"
        )
