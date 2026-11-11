from django.urls import path

from .probability_profile import probability_profile
from .oauth_views import mobile_authorize, mobile_logout, mobile_token

from .views import (
    favorite_detail,
    favorites,
    home,
    match_analysis,
    match_detail,
    match_list,
    me,
    picks,
    subscription,
    team_detail,
    native_player_detail,
    search,
    competition_detail,
)


app_name = "api_v1"


urlpatterns = [
    path("oauth/authorize/", mobile_authorize, name="oauth-authorize"),
    path("oauth/token/", mobile_token, name="oauth-token"),
    path("oauth/logout/", mobile_logout, name="oauth-logout"),
    path("me", me, name="me"),
    path("me/", me),
    path("me/subscription", subscription, name="subscription"),
    path("me/subscription/", subscription),
    path("favorites", favorites, name="favorites"),
    path("favorites/", favorites),
    path(
        "favorites/<int:favorite_id>",
        favorite_detail,
        name="favorite-detail",
    ),
    path("favorites/<int:favorite_id>/", favorite_detail),
    path("home", home, name="home"),
    path("home/", home),
    path("search", search, name="search"),
    path("search/", search),
    path("competitions/<int:tournament_id>", competition_detail, name="competition-detail"),
    path("competitions/<int:tournament_id>/", competition_detail),
    path("teams/<int:team_id>", team_detail, name="team-detail"),
    path("teams/<int:team_id>/", team_detail),
    path("players/api-football/<int:player_id>", native_player_detail,
         name="native-player-detail"),
    path("players/api-football/<int:player_id>/", native_player_detail),
    path("matches", match_list, name="match-list"),
    path("matches/", match_list),
    path(
        "matches/<int:match_id>",
        match_detail,
        name="match-detail",
    ),
    path("matches/<int:match_id>/", match_detail),
    path(
        "matches/<int:match_id>/probability-profile",
        probability_profile,
        name="probability-profile",
    ),
    path(
        "matches/<int:match_id>/probability-profile/",
        probability_profile,
    ),
    path(
        "matches/<int:match_id>/analysis",
        match_analysis,
        name="match-analysis",
    ),
    path(
        "matches/<int:match_id>/analysis/",
        match_analysis,
    ),
    path("picks", picks, name="picks"),
    path("picks/", picks),
]
