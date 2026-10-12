from __future__ import annotations

import hashlib
import secrets
from urllib.parse import urlencode

import httpx


TIKTOK_AUTHORIZE_URL = (
    "https://www.tiktok.com/v2/auth/authorize/"
)

TIKTOK_TOKEN_URL = (
    "https://open.tiktokapis.com/v2/oauth/token/"
)


class TikTokOAuthError(RuntimeError):
    """
    Safe OAuth integration error.

    Tokens, authorization codes and client secrets must never be
    included in this exception's message.
    """


def generate_oauth_state() -> str:
    return secrets.token_urlsafe(32)


def digest_oauth_state(state: str) -> str:
    return hashlib.sha256(
        state.encode("utf-8")
    ).hexdigest()


def build_authorization_url(
    *,
    client_key: str,
    redirect_uri: str,
    scopes: list[str],
    state: str,
) -> str:
    if not client_key:
        raise TikTokOAuthError(
            "TikTok client key is not configured."
        )

    if not redirect_uri.startswith("https://"):
        raise TikTokOAuthError(
            "TikTok redirect URI must use HTTPS."
        )

    if not scopes:
        raise TikTokOAuthError(
            "TikTok OAuth scopes are not configured."
        )

    query = urlencode(
        {
            "client_key": client_key,
            "response_type": "code",
            "scope": ",".join(scopes),
            "redirect_uri": redirect_uri,
            "state": state,
        }
    )

    return f"{TIKTOK_AUTHORIZE_URL}?{query}"


def _positive_int(
    payload: dict,
    key: str,
) -> int:
    try:
        value = int(payload[key])
    except (KeyError, TypeError, ValueError) as exc:
        raise TikTokOAuthError(
            f"TikTok token response is missing {key}."
        ) from exc

    if value <= 0:
        raise TikTokOAuthError(
            f"TikTok token response contains invalid {key}."
        )

    return value


def _normalize_token_payload(
    payload: object,
) -> dict:
    if not isinstance(payload, dict):
        raise TikTokOAuthError(
            "TikTok token endpoint returned invalid data."
        )

    required_strings = (
        "access_token",
        "refresh_token",
        "open_id",
        "scope",
        "token_type",
    )

    normalized: dict[str, str | int] = {}

    for key in required_strings:
        value = payload.get(key)

        if not isinstance(value, str) or not value:
            raise TikTokOAuthError(
                "TikTok token response is missing "
                f"{key}."
            )

        normalized[key] = value

    normalized["expires_in"] = _positive_int(
        payload,
        "expires_in",
    )

    normalized["refresh_expires_in"] = (
        _positive_int(
            payload,
            "refresh_expires_in",
        )
    )

    return normalized


def _token_error_code(
    payload: dict,
) -> str:
    error = payload.get("error")

    if isinstance(error, dict):
        value = (
            error.get("code")
            or error.get("error")
            or "unknown"
        )
    else:
        value = error or "unknown"

    return str(value)[:100]


def _post_token_request(
    *,
    form: dict[str, str],
    rejection_context: str,
    client: httpx.Client | None = None,
) -> dict:
    owns_client = client is None

    if client is None:
        client = httpx.Client(
            timeout=httpx.Timeout(15.0)
        )

    try:
        try:
            response = client.post(
                TIKTOK_TOKEN_URL,
                headers={
                    "Content-Type":
                        "application/x-www-form-urlencoded",
                    "Cache-Control": "no-cache",
                },
                data=form,
            )

            response.raise_for_status()

        except httpx.HTTPError as exc:
            raise TikTokOAuthError(
                "TikTok token endpoint request failed."
            ) from exc

        try:
            payload = response.json()
        except ValueError as exc:
            raise TikTokOAuthError(
                "TikTok token endpoint returned invalid JSON."
            ) from exc

        if not isinstance(payload, dict):
            raise TikTokOAuthError(
                "TikTok token endpoint returned invalid data."
            )

        if payload.get("error"):
            error_code = _token_error_code(payload)

            raise TikTokOAuthError(
                f"TikTok rejected {rejection_context} "
                f"({error_code})."
            )

        return _normalize_token_payload(payload)

    finally:
        if owns_client:
            client.close()


def exchange_authorization_code(
    *,
    code: str,
    client_key: str,
    client_secret: str,
    redirect_uri: str,
    client: httpx.Client | None = None,
) -> dict:
    """
    Exchange an authorization code for TikTok user tokens.

    The caller owns `client` when one is supplied. Otherwise this
    function creates and closes its own HTTP client.
    """

    if not code:
        raise TikTokOAuthError(
            "TikTok authorization code is missing."
        )

    if not client_key or not client_secret:
        raise TikTokOAuthError(
            "TikTok OAuth credentials are not configured."
        )

    if not redirect_uri:
        raise TikTokOAuthError(
            "TikTok redirect URI is not configured."
        )

    return _post_token_request(
        form={
            "client_key": client_key,
            "client_secret": client_secret,
            "code": code,
            "grant_type": "authorization_code",
            "redirect_uri": redirect_uri,
        },
        rejection_context="token exchange",
        client=client,
    )


def refresh_access_token(
    *,
    refresh_token: str,
    client_key: str,
    client_secret: str,
    client: httpx.Client | None = None,
) -> dict:
    """
    Refresh a TikTok user access token.

    TikTok may rotate the refresh token. The caller must persist the
    refresh_token returned by this function, even when it differs from
    the value supplied in this request.
    """

    if not refresh_token:
        raise TikTokOAuthError(
            "TikTok refresh token is missing."
        )

    if not client_key or not client_secret:
        raise TikTokOAuthError(
            "TikTok OAuth credentials are not configured."
        )

    return _post_token_request(
        form={
            "client_key": client_key,
            "client_secret": client_secret,
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
        },
        rejection_context="token refresh",
        client=client,
    )
