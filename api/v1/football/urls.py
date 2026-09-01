from django.urls import path

from .views import (
    SeasonDetailView,
    SeasonListView,
    TeamDetailView,
    TeamListView,
    TournamentDetailView,
    TournamentListView,
)


urlpatterns = [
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
