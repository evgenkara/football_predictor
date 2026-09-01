from django.urls import path

from .views import app_shell


app_name = "webapp"

urlpatterns = [
    path("", app_shell, name="app"),
]
