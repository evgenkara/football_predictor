from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

import httpx

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from web.models import TikTokAccountCredential

from .tiktok_oauth import (
    TikTokOAuthError,
    refresh_access_token,
)


TIKTOK_CREATOR_INFO_URL = (
    "https://open.tiktokapis.com"
    "/v2/post/publish/creator_info/query/"
)

ACCESS_TOKEN_REFRESH_SKEW = timedelta(
    minutes=15
)


class TikTokPostingError(RuntimeError):
    """
    Safe Content Posting integration error.

    Access tokens, refresh tokens, client secrets and complete TikTok
    response bodies must never be included in exception messages.
    """


class TikTokPostingAPIError(TikTokPostingError):
    def __init__(
        self,
        *,
        code: str,
    ) -> None:
        self.code = code

        super().__init__(
            f"TikTok API request failed ({code})."
        )


@dataclass(frozen=True)
class TikTokCreatorInfo:
    creator_username: str
    creator_nickname: str
    creator_avatar_url: str
    privacy_level_options: tuple[str, ...]
    comment_disabled: bool
    duet_disabled: bool
    stitch_disabled: bool
    max_video_post_duration_sec: int


def active_tiktok_integration_key() -> str:
    environment = str(
        settings.TIKTOK_ENVIRONMENT
    ).strip().lower()

    if environment not in {
        "sandbox",
        "production",
    }:
        raise TikTokPostingError(
            "TikTok environment is invalid."
        )

    return (
        "magicscore-primary-"
        f"{environment}"
    )


def _granted_scopes(
    scope_value: str,
) -> set[str]:
    return {
        item.strip()
        for item in scope_value.split(",")
        if item.strip()
    }


def _required_scopes() -> set[str]:
    return {
        str(item).strip()
        for item in settings.TIKTOK_ACCOUNT_SCOPES
        if str(item).strip()
    }


def _scope_is_sufficient(
    scope_value: str,
) -> bool:
    return _required_scopes().issubset(
        _granted_scopes(scope_value)
    )


def get_valid_access_token(
    *,
    integration_key: str | None = None,
    force_refresh: bool = False,
    client: httpx.Client | None = None,
) -> str:
    """
    Return a usable access token.

    Refreshes automatically when:
      * force_refresh=True
      * access token is missing
      * expiry is missing
      * token expires within five minutes

    A row lock serializes refreshes so a rotated refresh token cannot
    be overwritten by concurrent workers.
    """

    key = (
        integration_key
        or active_tiktok_integration_key()
    )

    with transaction.atomic():
        try:
            credential = (
                TikTokAccountCredential.objects
                .select_for_update()
                .get(integration_key=key)
            )
        except TikTokAccountCredential.DoesNotExist as exc:
            raise TikTokPostingError(
                "TikTok account is not authorized."
            ) from exc

        now = timezone.now()

        access_is_fresh = bool(
            credential.access_token_ciphertext
            and credential.access_token_expires_at
            and (
                credential.access_token_expires_at
                > now + ACCESS_TOKEN_REFRESH_SKEW
            )
        )

        if (
            access_is_fresh
            and not force_refresh
        ):
            return credential.get_access_token()

        if not credential.refresh_token_ciphertext:
            raise TikTokPostingError(
                "TikTok refresh token is unavailable; "
                "reauthorization is required."
            )

        if (
            credential.refresh_token_expires_at is None
            or credential.refresh_token_expires_at <= now
        ):
            raise TikTokPostingError(
                "TikTok refresh token has expired; "
                "reauthorization is required."
            )

        refresh_token = (
            credential.get_refresh_token()
        )

        try:
            token_data = refresh_access_token(
                refresh_token=refresh_token,
                client_key=settings.TIKTOK_CLIENT_KEY,
                client_secret=(
                    settings.TIKTOK_CLIENT_SECRET
                ),
                client=client,
            )
        except TikTokOAuthError as exc:
            raise TikTokPostingError(
                "TikTok access token could not be refreshed."
            ) from exc

        if not _scope_is_sufficient(
            str(token_data["scope"])
        ):
            raise TikTokPostingError(
                "TikTok refreshed authorization does not "
                "contain the required scopes."
            )

        refreshed_at = timezone.now()

        credential.open_id = str(
            token_data["open_id"]
        )

        credential.scope = str(
            token_data["scope"]
        )

        credential.token_type = str(
            token_data["token_type"]
        )

        credential.set_access_token(
            str(token_data["access_token"])
        )

        # TikTok explicitly allows refresh-token rotation.
        # Always persist the refresh token returned by TikTok.
        credential.set_refresh_token(
            str(token_data["refresh_token"])
        )

        credential.access_token_expires_at = (
            refreshed_at
            + timedelta(
                seconds=int(
                    token_data["expires_in"]
                )
            )
        )

        credential.refresh_token_expires_at = (
            refreshed_at
            + timedelta(
                seconds=int(
                    token_data[
                        "refresh_expires_in"
                    ]
                )
            )
        )

        credential.last_refreshed_at = (
            refreshed_at
        )

        credential.save(
            update_fields=[
                "open_id",
                "scope",
                "token_type",
                "access_token_ciphertext",
                "refresh_token_ciphertext",
                "access_token_expires_at",
                "refresh_token_expires_at",
                "last_refreshed_at",
                "updated_at",
            ]
        )

        return str(
            token_data["access_token"]
        )


def _parse_creator_info(
    payload: object,
) -> TikTokCreatorInfo:
    if not isinstance(payload, dict):
        raise TikTokPostingError(
            "TikTok Creator Info returned invalid data."
        )

    error = payload.get("error")

    if not isinstance(error, dict):
        raise TikTokPostingError(
            "TikTok Creator Info returned invalid error data."
        )

    error_code = str(
        error.get("code") or "unknown"
    )

    if error_code != "ok":
        raise TikTokPostingAPIError(
            code=error_code[:100]
        )

    data = payload.get("data")

    if not isinstance(data, dict):
        raise TikTokPostingError(
            "TikTok Creator Info is missing data."
        )

    creator_username = data.get(
        "creator_username"
    )

    creator_nickname = data.get(
        "creator_nickname"
    )

    creator_avatar_url = data.get(
        "creator_avatar_url",
        "",
    )

    privacy_options = data.get(
        "privacy_level_options"
    )

    comment_disabled = data.get(
        "comment_disabled"
    )

    duet_disabled = data.get(
        "duet_disabled"
    )

    stitch_disabled = data.get(
        "stitch_disabled"
    )

    max_duration = data.get(
        "max_video_post_duration_sec"
    )

    if not isinstance(
        creator_username,
        str,
    ):
        raise TikTokPostingError(
            "TikTok Creator Info contains invalid username."
        )

    if not isinstance(
        creator_nickname,
        str,
    ):
        raise TikTokPostingError(
            "TikTok Creator Info contains invalid nickname."
        )

    if not isinstance(
        creator_avatar_url,
        str,
    ):
        raise TikTokPostingError(
            "TikTok Creator Info contains invalid avatar URL."
        )

    if (
        not isinstance(privacy_options, list)
        or not privacy_options
        or not all(
            isinstance(item, str) and item
            for item in privacy_options
        )
    ):
        raise TikTokPostingError(
            "TikTok Creator Info contains invalid "
            "privacy options."
        )

    for value, name in (
        (
            comment_disabled,
            "comment_disabled",
        ),
        (
            duet_disabled,
            "duet_disabled",
        ),
        (
            stitch_disabled,
            "stitch_disabled",
        ),
    ):
        if not isinstance(value, bool):
            raise TikTokPostingError(
                "TikTok Creator Info contains invalid "
                f"{name}."
            )

    if (
        not isinstance(max_duration, int)
        or isinstance(max_duration, bool)
        or max_duration <= 0
    ):
        raise TikTokPostingError(
            "TikTok Creator Info contains invalid "
            "maximum video duration."
        )

    return TikTokCreatorInfo(
        creator_username=creator_username,
        creator_nickname=creator_nickname,
        creator_avatar_url=creator_avatar_url,
        privacy_level_options=tuple(
            privacy_options
        ),
        comment_disabled=comment_disabled,
        duet_disabled=duet_disabled,
        stitch_disabled=stitch_disabled,
        max_video_post_duration_sec=(
            max_duration
        ),
    )


def _query_creator_info_once(
    *,
    access_token: str,
    client: httpx.Client,
) -> TikTokCreatorInfo:
    try:
        response = client.post(
            TIKTOK_CREATOR_INFO_URL,
            headers={
                "Authorization":
                    f"Bearer {access_token}",
                "Content-Type":
                    "application/json; charset=UTF-8",
            },
        )
    except httpx.HTTPError as exc:
        raise TikTokPostingError(
            "TikTok Creator Info request failed."
        ) from exc

    try:
        payload = response.json()
    except ValueError as exc:
        raise TikTokPostingError(
            "TikTok Creator Info returned invalid JSON."
        ) from exc

    return _parse_creator_info(payload)


def query_creator_info(
    *,
    integration_key: str | None = None,
    client: httpx.Client | None = None,
) -> TikTokCreatorInfo:
    """
    Query the latest creator capabilities.

    If TikTok says that a seemingly valid access token is invalid or
    expired, force one refresh and retry exactly once.
    """

    owns_client = client is None

    if client is None:
        client = httpx.Client(
            timeout=httpx.Timeout(15.0)
        )

    try:
        access_token = get_valid_access_token(
            integration_key=integration_key,
            client=client,
        )

        try:
            return _query_creator_info_once(
                access_token=access_token,
                client=client,
            )

        except TikTokPostingAPIError as exc:
            if exc.code != "access_token_invalid":
                raise

        # Exactly one recovery attempt.
        access_token = get_valid_access_token(
            integration_key=integration_key,
            force_refresh=True,
            client=client,
        )

        return _query_creator_info_once(
            access_token=access_token,
            client=client,
        )

    finally:
        if owns_client:
            client.close()
