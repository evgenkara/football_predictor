from django.urls import path

from .views import (
    match_detail,
    match_list,
)


app_name = "api_v1"


urlpatterns = [
    path(
        "matches/",
        match_list,
        name="match-list",
    ),
    path(
        "matches/<int:match_id>/",
        match_detail,
        name="match-detail",
    ),
]
