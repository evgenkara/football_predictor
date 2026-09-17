from django.urls import path

from .views import home, match_detail, match_live_state


app_name = "web"


urlpatterns = [
    path(
        "",
        home,
        name="home",
    ),
    path(
        "match/<int:match_id>/live-state/",
        match_live_state,
        name="match-live-state",
    ),

    path(
        "match/<int:match_id>/",
        match_detail,
        name="match-detail",
    ),
]
