from __future__ import annotations

import hmac
import time
from datetime import timedelta

from django.conf import settings
from django.contrib.admin.views.decorators import (
    staff_member_required,
)
from django.db import transaction
from django.http import HttpResponse
from django.shortcuts import redirect
from django.utils import timezone
from django.views.decorators.http import (
    require_GET,
    require_http_methods,
)

from .models import TikTokAccountCredential
from .services.tiktok_oauth import (
    TikTokOAuthError,
    build_authorization_url,
    digest_oauth_state,
    exchange_authorization_code,
    generate_oauth_state,
)


STATE_DIGEST_SESSION_KEY = (
    "tiktok_account_oauth_state_digest"
)

STATE_ISSUED_AT_SESSION_KEY = (
    "tiktok_account_oauth_state_issued_at"
)

def tiktok_integration_key() -> str:
    """
    Keep Sandbox and Production authorizations isolated.

    This prevents a Sandbox OAuth run from overwriting the
    Production refresh token and vice versa.
    """
    return (
        "magicscore-primary-"
        f"{settings.TIKTOK_ENVIRONMENT}"
    )


def _oauth_response(
    body: str,
    *,
    status: int = 200,
) -> HttpResponse:
    response = HttpResponse(
        body,
        status=status,
        content_type="text/plain; charset=utf-8",
    )

    response["Cache-Control"] = (
        "no-store, no-cache, must-revalidate, max-age=0"
    )
    response["Pragma"] = "no-cache"
    response["X-Robots-Tag"] = (
        "noindex, nofollow, noarchive"
    )

    return response


def _clear_pending_state(request) -> None:
    request.session.pop(
        STATE_DIGEST_SESSION_KEY,
        None,
    )
    request.session.pop(
        STATE_ISSUED_AT_SESSION_KEY,
        None,
    )


def _consume_valid_state(
    request,
    received_state: str,
) -> bool:
    expected_digest = request.session.get(
        STATE_DIGEST_SESSION_KEY
    )

    issued_at = request.session.get(
        STATE_ISSUED_AT_SESSION_KEY
    )

    if (
        not received_state
        or not expected_digest
        or issued_at is None
    ):
        return False

    try:
        age_seconds = (
            int(time.time()) - int(issued_at)
        )
    except (TypeError, ValueError):
        _clear_pending_state(request)
        return False

    ttl = int(
        settings.TIKTOK_OAUTH_STATE_TTL_SECONDS
    )

    if age_seconds < 0 or age_seconds > ttl:
        _clear_pending_state(request)
        return False

    received_digest = digest_oauth_state(
        received_state
    )

    if not hmac.compare_digest(
        received_digest,
        expected_digest,
    ):
        # Do not clear the legitimate pending state merely because
        # somebody supplied an invalid state value.
        return False

    # One-time state: consume before exchanging the authorization code.
    _clear_pending_state(request)

    return True


def _oauth_config_is_complete() -> bool:
    return bool(
        settings.TIKTOK_CLIENT_KEY
        and settings.TIKTOK_CLIENT_SECRET
        and settings.TIKTOK_ACCOUNT_REDIRECT_URI
        and settings.TIKTOK_ACCOUNT_SCOPES
    )


@require_http_methods(["GET", "HEAD"])
def tiktok_oauth_callback(request):
    """
    Legacy/general callback retained for compatibility.

    The Content Posting API account authorization uses
    tiktok_account_callback instead.
    """

    return _oauth_response(
        "Magicscore TikTok authorization endpoint is available."
    )


@staff_member_required(
    login_url="/account/login/"
)
@require_GET
def tiktok_account_connect(request):
    """
    Start the project-level TikTok creator authorization flow.

    Only Django staff users may initiate/re-authorize the account.
    """

    if not _oauth_config_is_complete():
        return _oauth_response(
            "TikTok integration is not configured.",
            status=503,
        )

    state = generate_oauth_state()

    request.session[
        STATE_DIGEST_SESSION_KEY
    ] = digest_oauth_state(state)

    request.session[
        STATE_ISSUED_AT_SESSION_KEY
    ] = int(time.time())

    request.session.modified = True

    try:
        authorization_url = (
            build_authorization_url(
                client_key=settings.TIKTOK_CLIENT_KEY,
                redirect_uri=(
                    settings.TIKTOK_ACCOUNT_REDIRECT_URI
                ),
                scopes=(
                    settings.TIKTOK_ACCOUNT_SCOPES
                ),
                state=state,
            )
        )
    except TikTokOAuthError:
        _clear_pending_state(request)

        return _oauth_response(
            "TikTok integration is not configured.",
            status=503,
        )

    return redirect(authorization_url)


@require_GET
def tiktok_account_callback(request):
    """
    Handle TikTok Login Kit authorization response.

    This route is intentionally public because TikTok redirects the
    browser here. Authorization is protected by a short-lived,
    one-time state token bound to the Django session.
    """

    received_state = request.GET.get(
        "state",
        "",
    )

    if not _consume_valid_state(
        request,
        received_state,
    ):
        return _oauth_response(
            "TikTok authorization state is invalid or expired.",
            status=400,
        )

    if request.GET.get("error"):
        return _oauth_response(
            "TikTok authorization was not completed.",
            status=400,
        )

    code = request.GET.get(
        "code",
        "",
    )

    if not code:
        return _oauth_response(
            "TikTok authorization code is missing.",
            status=400,
        )

    if not _oauth_config_is_complete():
        return _oauth_response(
            "TikTok integration is not configured.",
            status=503,
        )

    try:
        token_data = exchange_authorization_code(
            code=code,
            client_key=settings.TIKTOK_CLIENT_KEY,
            client_secret=(
                settings.TIKTOK_CLIENT_SECRET
            ),
            redirect_uri=(
                settings.TIKTOK_ACCOUNT_REDIRECT_URI
            ),
        )
    except TikTokOAuthError:
        return _oauth_response(
            "TikTok authorization could not be completed.",
            status=502,
        )

    granted_scopes = {
        scope.strip()
        for scope in token_data["scope"].split(",")
        if scope.strip()
    }

    required_scopes = set(
        settings.TIKTOK_ACCOUNT_SCOPES
    )

    if not required_scopes.issubset(
        granted_scopes
    ):
        return _oauth_response(
            "TikTok did not grant the required permissions.",
            status=400,
        )

    now = timezone.now()

    with transaction.atomic():
        credential, _ = (
            TikTokAccountCredential.objects.get_or_create(
                integration_key=tiktok_integration_key()
            )
        )

        credential.open_id = token_data["open_id"]
        credential.scope = token_data["scope"]
        credential.token_type = token_data["token_type"]

        credential.set_access_token(
            token_data["access_token"]
        )

        credential.set_refresh_token(
            token_data["refresh_token"]
        )

        credential.access_token_expires_at = (
            now
            + timedelta(
                seconds=token_data["expires_in"]
            )
        )

        credential.refresh_token_expires_at = (
            now
            + timedelta(
                seconds=(
                    token_data[
                        "refresh_expires_in"
                    ]
                )
            )
        )

        credential.authorized_at = now
        credential.last_refreshed_at = None

        credential.save()

    return _oauth_response(
        "Magicscore TikTok account connected successfully."
    )
