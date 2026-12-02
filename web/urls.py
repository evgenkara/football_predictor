from django.contrib.auth import views as auth_views
from django.urls import path, re_path
from django.views.generic import RedirectView

from .legal_views import (
    cookie_policy,
    pricing_page,
    refund_policy,
    legacy_content_gone,
    policy_page,
    privacy_policy,
    terms_page,
)

from .seo_views import (
    robots_txt,
    sitemap_index,
    sitemap_focus,
    sitemap_matches,
    sitemap_players,
    sitemap_static,
    sitemap_teams,
)

from .views import home, live_matches, tournament_detail, match_detail, match_live_state
from .team_views import team_detail
from .native_player_views import native_player_detail
from .search_views import search_api
from .tiktok_views import (
    tiktok_account_callback,
    tiktok_account_connect,
    tiktok_oauth_callback,
)
from .billing_views import (paddle_checkout, paddle_webhook, paddle_live_webhook, paddle_customer_portal)
from .account_views import (
    account_center,
    account_favorite_delete,
    account_login,
    account_register,
    account_logout,
)
from .control_views import control_center, control_ingest


app_name = "web"


urlpatterns = [
    path("control/ingest/", control_ingest, name="control-ingest"),
    path("control/", control_center, name="control-center"),
    path("pricing/", pricing_page, name="pricing"),
    path("tournaments/<int:tournament_id>/", tournament_detail, name="tournament-detail"),
    path("refunds/", refund_policy, name="refund-policy"),
    path("account/checkout/", paddle_checkout, name="paddle-checkout"),
    path("billing/paddle/webhook/", paddle_webhook, name="paddle-webhook"),
    path("billing/paddle/live/webhook/", paddle_live_webhook, name="paddle-live-webhook"),
    path("account/billing/manage/", paddle_customer_portal, name="paddle-customer-portal"),
    path(
        "tiktok/oauth/callback/",
        tiktok_oauth_callback,
        name="tiktok-oauth-callback",
    ),
    path(
        "tiktok/account/connect/",
        tiktok_account_connect,
        name="tiktok-account-connect",
    ),
    path(
        "tiktok/account/callback/",
        tiktok_account_callback,
        name="tiktok-account-callback",
    ),
    path(
        "privacy/",
        privacy_policy,
        name="privacy-policy",
    ),
    path(
        "cookies/",
        cookie_policy,
        name="cookie-policy",
    ),
    path(
        "policy/",
        policy_page,
        name="policy",
    ),
    path(
        "terms/",
        terms_page,
        name="terms",
    ),
    re_path(
        r"^(?:article|category|tag|author)(?:/.*)?$",
        legacy_content_gone,
        name="legacy-content-gone",
    ),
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
        "sitemap-focus-tournaments-<int:page>.xml",
        sitemap_focus, {"kind": "tournaments"},
        name="sitemap-focus-tournaments",
    ),
    path(
        "sitemap-focus-matches-<int:page>.xml",
        sitemap_focus, {"kind": "matches"},
        name="sitemap-focus-matches",
    ),
    path(
        "sitemap-focus-players-<int:page>.xml",
        sitemap_focus, {"kind": "players"},
        name="sitemap-focus-players",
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
        "sitemap-players-<int:page>.xml",
        sitemap_players,
        name="sitemap-players",
    ),
    path(
        "account/login/",
        account_login,
        name="account-login",
    ),
    path(
        "account/password-reset/",
        auth_views.PasswordResetView.as_view(
            template_name="web/password_reset_form.html",
            email_template_name="web/password_reset_email.txt",
            subject_template_name="web/password_reset_subject.txt",
            success_url="/account/password-reset/done/",
        ),
        name="password-reset",
    ),
    path(
        "account/password-reset/done/",
        auth_views.PasswordResetDoneView.as_view(
            template_name="web/password_reset_done.html",
        ),
        name="password-reset-done",
    ),
    path(
        "account/reset/<uidb64>/<token>/",
        auth_views.PasswordResetConfirmView.as_view(
            template_name="web/password_reset_confirm.html",
            success_url="/account/reset/done/",
        ),
        name="password-reset-confirm",
    ),
    path(
        "account/reset/done/",
        auth_views.PasswordResetCompleteView.as_view(
            template_name="web/password_reset_complete.html",
        ),
        name="password-reset-complete",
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
        "player/<int:player_id>/",
        native_player_detail,
        name="native-player",
    ),
    path(
        "players/api-football/<int:player_id>/",
        RedirectView.as_view(pattern_name="web:native-player", permanent=True),
        name="native-player-legacy",
    ),
    path(
        "live/",
        live_matches,
        name="live-matches",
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
