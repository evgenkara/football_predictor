from django.urls import path

from .views import app_shell, match_detail


app_name = "webapp"

urlpatterns = [
    path("", app_shell, name="app"),
    path("matches/<int:match_id>/", match_detail, name="match-detail"),
]
