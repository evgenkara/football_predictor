from django.urls import path

from .views import (
    favorite_detail,
    favorites,
    home,
    match_detail,
    match_list,
    me,
    picks,
    subscription,
)


app_name = "api_v1"


urlpatterns = [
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
    path("matches", match_list, name="match-list"),
    path("matches/", match_list),
    path(
        "matches/<int:match_id>",
        match_detail,
        name="match-detail",
    ),
    path("matches/<int:match_id>/", match_detail),
    path("picks", picks, name="picks"),
    path("picks/", picks),
]
