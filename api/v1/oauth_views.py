import base64
import hashlib
import re
import secrets
from datetime import timedelta
from urllib.parse import urlencode

from django.contrib.auth.views import redirect_to_login
from django.conf import settings
from django.db import transaction
from django.http import JsonResponse, HttpResponse, HttpResponseBadRequest
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST
from rest_framework.exceptions import AuthenticationFailed

from api.models import (
    MobileAccessToken, MobileAuthorizationCode, MobileRefreshToken,
    oauth_token_digest,
)
from .authentication import MobileBearerAuthentication


CLIENT_ID = "magicscore-android"
REDIRECT_URIS = frozenset({
    "com.magicscore.app://oauth2redirect",
    *({"com.magicscore.app.debug://oauth2redirect"} if settings.DEBUG else set()),
})
ACCESS_LIFETIME = timedelta(minutes=10)
REFRESH_LIFETIME = timedelta(days=30)
CODE_LIFETIME = timedelta(minutes=5)
PKCE_RE = re.compile(r"^[A-Za-z0-9._~-]{43,128}$")


def _oauth_error(code, status=400):
    return JsonResponse({"error": code}, status=status)


def _valid_authorize(params):
    return (
        params.get("response_type") == "code"
        and params.get("client_id") == CLIENT_ID
        and params.get("redirect_uri") in REDIRECT_URIS
        and params.get("code_challenge_method") == "S256"
        and PKCE_RE.fullmatch(params.get("code_challenge", "")) is not None
        and 16 <= len(params.get("state", "")) <= 256
    )


@require_GET
def mobile_authorize(request):
    if not _valid_authorize(request.GET):
        return HttpResponseBadRequest("Invalid OAuth authorization request")
    if not request.user.is_authenticated:
        return redirect_to_login(request.get_full_path(), "/account/login/")

    raw_code = secrets.token_urlsafe(48)
    MobileAuthorizationCode.objects.create(
        user=request.user,
        code_hash=oauth_token_digest(raw_code),
        client_id=CLIENT_ID,
        redirect_uri=request.GET["redirect_uri"],
        code_challenge=request.GET["code_challenge"],
        expires_at=timezone.now() + CODE_LIFETIME,
    )
    target = request.GET["redirect_uri"] + "?" + urlencode({
        "code": raw_code,
        "state": request.GET["state"],
    })
    # The exact package-owned custom scheme is allow-listed above. Django's
    # generic redirect response intentionally rejects non-HTTP schemes.
    response = HttpResponse(status=302)
    response["Location"] = target
    return response


def _issue_tokens(user, *, family_id=None):
    refresh_value = secrets.token_urlsafe(64)
    refresh = MobileRefreshToken.objects.create(
        user=user, token_hash=oauth_token_digest(refresh_value),
        client_id=CLIENT_ID, expires_at=timezone.now() + REFRESH_LIFETIME,
        **({"family_id": family_id} if family_id else {}),
    )
    access_value = secrets.token_urlsafe(48)
    MobileAccessToken.objects.create(
        user=user, token_hash=oauth_token_digest(access_value),
        refresh_token=refresh, expires_at=timezone.now() + ACCESS_LIFETIME,
    )
    return access_value, refresh_value


@csrf_exempt
@require_POST
def mobile_token(request):
    grant = request.POST.get("grant_type")
    if request.POST.get("client_id") != CLIENT_ID:
        return _oauth_error("invalid_client", 401)
    now = timezone.now()

    if grant == "authorization_code":
        verifier = request.POST.get("code_verifier", "")
        if PKCE_RE.fullmatch(verifier) is None:
            return _oauth_error("invalid_grant")
        challenge = base64.urlsafe_b64encode(
            hashlib.sha256(verifier.encode("ascii")).digest()
        ).rstrip(b"=").decode("ascii")
        with transaction.atomic():
            code = MobileAuthorizationCode.objects.select_for_update().filter(
                code_hash=oauth_token_digest(request.POST.get("code", "")),
                client_id=CLIENT_ID,
                redirect_uri=request.POST.get("redirect_uri", ""),
                consumed_at__isnull=True, expires_at__gt=now,
            ).first()
            if code is None or not secrets.compare_digest(code.code_challenge, challenge):
                return _oauth_error("invalid_grant")
            code.consumed_at = now
            code.save(update_fields=["consumed_at"])
            access, refresh = _issue_tokens(code.user)
    elif grant == "refresh_token":
        digest = oauth_token_digest(request.POST.get("refresh_token", ""))
        with transaction.atomic():
            old = MobileRefreshToken.objects.select_for_update().filter(
                token_hash=digest, client_id=CLIENT_ID,
            ).first()
            if old is None:
                return _oauth_error("invalid_grant")
            if old.revoked_at is not None:
                MobileRefreshToken.objects.filter(
                    family_id=old.family_id, revoked_at__isnull=True,
                ).update(revoked_at=now)
                MobileAccessToken.objects.filter(
                    refresh_token__family_id=old.family_id, revoked_at__isnull=True,
                ).update(revoked_at=now)
                return _oauth_error("invalid_grant")
            if old.expires_at <= now:
                old.revoked_at = now
                old.save(update_fields=["revoked_at"])
                return _oauth_error("invalid_grant")
            old.revoked_at = now
            old.save(update_fields=["revoked_at"])
            old.access_tokens.filter(revoked_at__isnull=True).update(revoked_at=now)
            access, refresh = _issue_tokens(old.user, family_id=old.family_id)
            replacement = MobileRefreshToken.objects.get(token_hash=oauth_token_digest(refresh))
            old.replaced_by = replacement
            old.save(update_fields=["replaced_by"])
    else:
        return _oauth_error("unsupported_grant_type")

    return JsonResponse({
        "access_token": access, "token_type": "Bearer",
        "expires_in": int(ACCESS_LIFETIME.total_seconds()),
        "refresh_token": refresh,
    })


@csrf_exempt
@require_POST
def mobile_logout(request):
    try:
        auth = MobileBearerAuthentication().authenticate(request)
    except AuthenticationFailed:
        return _oauth_error("invalid_token", 401)
    if auth is None:
        return _oauth_error("invalid_token", 401)
    _, access = auth
    now = timezone.now()
    family = access.refresh_token.family_id
    MobileRefreshToken.objects.filter(
        family_id=family, revoked_at__isnull=True,
    ).update(revoked_at=now)
    MobileAccessToken.objects.filter(
        refresh_token__family_id=family, revoked_at__isnull=True,
    ).update(revoked_at=now)
    return JsonResponse({}, status=200)
