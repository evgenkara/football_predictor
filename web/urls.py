from django.urls import path

from .views import match_detail


app_name = "web"


urlpatterns = [
    path(
        "match/<int:match_id>/",
        match_detail,
        name="match-detail",
    ),
]
