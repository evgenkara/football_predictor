from django.urls import path

from .seo_views import (
    robots_txt,
    sitemap_index,
    sitemap_matches,
    sitemap_static,
    sitemap_teams,
)

from .views import home, match_detail, match_live_state
from .team_views import team_detail
from .search_views import search_api
from .account_views import (
    account_center,
    account_favorite_delete,
    account_login,
    account_register,
    account_logout,
)


app_name = "web"


urlpatterns = [
    path(
        "robots.txt",
        robots_txt,
        name="robots",
    ),
    path(
        "sitemap.xml",
        sitemap_index,
        name="sitemap-index",
    ),
    path(
        "sitemap-static.xml",
        sitemap_static,
        name="sitemap-static",
    ),
    path(
        "sitemap-teams-<int:page>.xml",
        sitemap_teams,
        name="sitemap-teams",
    ),
    path(
        "sitemap-matches-<int:page>.xml",
        sitemap_matches,
        name="sitemap-matches",
    ),
    path(
        "account/login/",
        account_login,
        name="account-login",
    ),
    path(
        "account/register/",
        account_register,
        name="account-register",
    ),
    path(
        "account/logout/",
        account_logout,
        name="account-logout",
    ),
    path(
        "account/favorites/<int:favorite_id>/delete/",
        account_favorite_delete,
        name="account-favorite-delete",
    ),
    path(
        "account/",
        account_center,
        name="account",
    ),
    path(
        "search/api/",
        search_api,
        name="search-api",
    ),
    path(
        "team/<int:team_id>/<slug:slug>/",
        team_detail,
        name="team-detail",
    ),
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
