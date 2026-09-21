from django.urls import path

from .views import home, match_detail, match_list, picks


app_name = "api_v1"


urlpatterns = [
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
