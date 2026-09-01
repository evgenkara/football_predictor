from rest_framework.generics import ListAPIView, RetrieveAPIView
from rest_framework.response import Response
from rest_framework.views import APIView

from football.application import catalog
from football.application import matches
from football.application import statistics
from predictions.services.snapshots import get_official_prediction_snapshot

from .pagination import CatalogPagination
from .serializers import (
    MatchQuerySerializer,
    MatchPredictionResponseSerializer,
    MatchSerializer,
    MatchStatisticsResponseSerializer,
    SeasonSerializer,
    TeamSerializer,
    TournamentSerializer,
)


class CatalogListView(ListAPIView):
    pagination_class = CatalogPagination


class TeamListView(CatalogListView):
    serializer_class = TeamSerializer

    def get_queryset(self):
        return catalog.list_teams()


class TeamDetailView(RetrieveAPIView):
    serializer_class = TeamSerializer

    def get_object(self):
        return catalog.get_team(self.kwargs["pk"])


class TournamentListView(CatalogListView):
    serializer_class = TournamentSerializer

    def get_queryset(self):
        return catalog.list_tournaments()


class TournamentDetailView(RetrieveAPIView):
    serializer_class = TournamentSerializer

    def get_object(self):
        return catalog.get_tournament(self.kwargs["pk"])


class SeasonListView(CatalogListView):
    serializer_class = SeasonSerializer

    def get_queryset(self):
        return catalog.list_seasons()


class SeasonDetailView(RetrieveAPIView):
    serializer_class = SeasonSerializer

    def get_object(self):
        return catalog.get_season(self.kwargs["pk"])


class MatchListView(CatalogListView):
    serializer_class = MatchSerializer

    def get_queryset(self):
        query = MatchQuerySerializer(data=self.request.query_params)
        query.is_valid(raise_exception=True)
        filters = query.validated_data
        return matches.list_matches(
            date=filters.get("date"),
            tournament_id=filters.get("tournament"),
            team_id=filters.get("team"),
            status=filters.get("status"),
        )


class MatchDetailView(RetrieveAPIView):
    serializer_class = MatchSerializer

    def get_object(self):
        return matches.get_match(self.kwargs["pk"])


class MatchStatisticsView(APIView):
    def get(self, request, pk):
        match, selected_statistics = statistics.get_match_statistics(pk)
        payload = {
            "match_id": match.id,
            "available": selected_statistics is not None,
            "statistics": selected_statistics,
        }
        return Response(MatchStatisticsResponseSerializer(payload).data)


class MatchPredictionView(APIView):
    def get(self, request, pk):
        match = matches.get_match(pk)
        snapshot = get_official_prediction_snapshot(match)
        payload = {
            "match_id": match.id,
            "available": snapshot is not None,
            "prediction": snapshot,
        }
        if snapshot is not None:
            payload["generated_at"] = snapshot.generated_at
        return Response(MatchPredictionResponseSerializer(payload).data)
