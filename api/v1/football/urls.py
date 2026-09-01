from django.urls import path

from .views import (
    MatchDetailView,
    MatchListView,
    MatchPredictionView,
    MatchStatisticsView,
    SeasonDetailView,
    SeasonListView,
    TeamDetailView,
    TeamListView,
    TournamentDetailView,
    TournamentListView,
)


urlpatterns = [
    path("matches/", MatchListView.as_view(), name="match-list"),
    path("matches/<int:pk>/", MatchDetailView.as_view(), name="match-detail"),
    path(
        "matches/<int:pk>/predictions/",
        MatchPredictionView.as_view(),
        name="match-predictions",
    ),
    path(
        "matches/<int:pk>/statistics/",
        MatchStatisticsView.as_view(),
        name="match-statistics",
    ),
    path("teams/", TeamListView.as_view(), name="team-list"),
    path("teams/<int:pk>/", TeamDetailView.as_view(), name="team-detail"),
    path("tournaments/", TournamentListView.as_view(), name="tournament-list"),
    path(
        "tournaments/<int:pk>/",
        TournamentDetailView.as_view(),
        name="tournament-detail",
    ),
    path("seasons/", SeasonListView.as_view(), name="season-list"),
    path("seasons/<int:pk>/", SeasonDetailView.as_view(), name="season-detail"),
]
