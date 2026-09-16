from django.urls import path

from .views import home, match_detail


app_name = "web"


urlpatterns = [
    path(
        "",
        home,
        name="home",
    ),
    path(
        "match/<int:match_id>/",
        match_detail,
        name="match-detail",
    ),
]
