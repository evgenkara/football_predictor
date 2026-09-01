from rest_framework.generics import ListAPIView, RetrieveAPIView

from football.application import catalog

from .pagination import CatalogPagination
from .serializers import SeasonSerializer, TeamSerializer, TournamentSerializer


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
