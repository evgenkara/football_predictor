"""Read-only queries for the public football catalog."""

from django.shortcuts import get_object_or_404

from football.models import Season, Team, Tournament


def list_teams():
    return Team.objects.order_by("name", "id")


def get_team(team_id):
    return get_object_or_404(list_teams(), pk=team_id)


def list_tournaments():
    return Tournament.objects.order_by("name", "id")


def get_tournament(tournament_id):
    return get_object_or_404(list_tournaments(), pk=tournament_id)


def list_seasons():
    return Season.objects.select_related("tournament").order_by(
        "tournament__name",
        "name",
        "id",
    )


def get_season(season_id):
    return get_object_or_404(list_seasons(), pk=season_id)
