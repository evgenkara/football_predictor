from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

import httpx

from .tiktok_posting import (
    TikTokPostingAPIError,
    TikTokPostingError,
    get_valid_access_token,
    query_creator_info,
)


TIKTOK_VIDEO_INIT_URL = (
    "https://open.tiktokapis.com"
    "/v2/post/publish/video/init/"
)

TIKTOK_STATUS_URL = (
    "https://open.tiktokapis.com"
    "/v2/post/publish/status/fetch/"
)

DEFAULT_CHUNK_SIZE = 10_000_000
MAX_SINGLE_CHUNK_SIZE = 64_000_000
MAX_CHUNK_COUNT = 1000


@dataclass(frozen=True)
class TikTokVideoUploadPlan:
    video_size: int
    chunk_size: int
    total_chunk_count: int
    mime_type: str


@dataclass(frozen=True)
class TikTokVideoPublishInit:
    publish_id: str
    upload_url: str
    upload_plan: TikTokVideoUploadPlan


@dataclass(frozen=True)
class TikTokPublishStatus:
    status: str
    fail_reason: str
    publicly_available_post_ids: tuple[int, ...]
    uploaded_bytes: int | None


def _video_mime_type(path: Path) -> str:
    suffix = path.suffix.lower()

    mapping = {
        ".mp4": "video/mp4",
        ".mov": "video/quicktime",
        ".webm": "video/webm",
    }

    try:
        return mapping[suffix]
    except KeyError as exc:
        raise TikTokPostingError(
            "Unsupported TikTok video file type."
        ) from exc


def build_video_upload_plan(
    video_path: str | Path,
) -> TikTokVideoUploadPlan:
    path = Path(video_path)

    if not path.is_file():
        raise TikTokPostingError(
            "TikTok video file does not exist."
        )

    video_size = path.stat().st_size

    if video_size <= 0:
        raise TikTokPostingError(
            "TikTok video file is empty."
        )

    mime_type = _video_mime_type(path)

    if video_size <= MAX_SINGLE_CHUNK_SIZE:
        return TikTokVideoUploadPlan(
            video_size=video_size,
            chunk_size=video_size,
            total_chunk_count=1,
            mime_type=mime_type,
        )

    chunk_size = DEFAULT_CHUNK_SIZE

    # TikTok defines total_chunk_count as floor(video_size /
    # chunk_size). Any remainder is appended to the final chunk.
    total_chunk_count = (
        video_size // chunk_size
    )

    if total_chunk_count < 1:
        total_chunk_count = 1

    if total_chunk_count > MAX_CHUNK_COUNT:
        raise TikTokPostingError(
            "TikTok video requires too many upload chunks."
        )

    return TikTokVideoUploadPlan(
        video_size=video_size,
        chunk_size=chunk_size,
        total_chunk_count=total_chunk_count,
        mime_type=mime_type,
    )


def _utf16_units(value: str) -> int:
    return len(
        value.encode("utf-16-le")
    ) // 2


def _validate_title(title: str) -> None:
    if _utf16_units(title) > 2200:
        raise TikTokPostingError(
            "TikTok video title exceeds 2200 UTF-16 units."
        )


def _parse_api_payload(
    payload: object,
) -> dict:
    if not isinstance(payload, dict):
        raise TikTokPostingError(
            "TikTok API returned invalid data."
        )

    error = payload.get("error")

    if not isinstance(error, dict):
        raise TikTokPostingError(
            "TikTok API returned invalid error data."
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
            "TikTok API response is missing data."
        )

    return data


def _post_json(
    *,
    url: str,
    access_token: str,
    body: dict,
    client: httpx.Client,
) -> dict:
    try:
        response = client.post(
            url,
            headers={
                "Authorization":
                    f"Bearer {access_token}",
                "Content-Type":
                    "application/json; charset=UTF-8",
            },
            json=body,
        )
    except httpx.HTTPError as exc:
        raise TikTokPostingError(
            "TikTok API request failed."
        ) from exc

    try:
        payload = response.json()
    except ValueError as exc:
        raise TikTokPostingError(
            "TikTok API returned invalid JSON."
        ) from exc

    return _parse_api_payload(payload)


def _post_json_with_auth_retry(
    *,
    url: str,
    body: dict,
    integration_key: str | None,
    client: httpx.Client,
) -> dict:
    access_token = get_valid_access_token(
        integration_key=integration_key,
        client=client,
    )

    try:
        return _post_json(
            url=url,
            access_token=access_token,
            body=body,
            client=client,
        )

    except TikTokPostingAPIError as exc:
        if exc.code != "access_token_invalid":
            raise

    access_token = get_valid_access_token(
        integration_key=integration_key,
        force_refresh=True,
        client=client,
    )

    return _post_json(
        url=url,
        access_token=access_token,
        body=body,
        client=client,
    )


def initialize_video_post(
    *,
    video_path: str | Path,
    title: str,
    privacy_level: str,
    allow_comment: bool = False,
    allow_duet: bool = False,
    allow_stitch: bool = False,
    integration_key: str | None = None,
    video_cover_timestamp_ms: int = 1000,
    brand_content_toggle: bool = False,
    brand_organic_toggle: bool = False,
    is_aigc: bool = False,
    client: httpx.Client | None = None,
) -> TikTokVideoPublishInit:
    """
    Validate creator capabilities and initialize a Direct Post
    FILE_UPLOAD transaction.

    This function does not upload the video itself.
    """

    _validate_title(title)

    plan = build_video_upload_plan(
        video_path
    )

    owns_client = client is None

    if client is None:
        client = httpx.Client(
            timeout=httpx.Timeout(30.0)
        )

    try:
        creator = query_creator_info(
            integration_key=integration_key,
            client=client,
        )

        if privacy_level not in (
            creator.privacy_level_options
        ):
            raise TikTokPostingError(
                "Requested TikTok privacy level is unavailable."
            )

        if (
            allow_comment
            and creator.comment_disabled
        ):
            raise TikTokPostingError(
                "TikTok comments are unavailable "
                "for this creator."
            )

        if (
            allow_duet
            and creator.duet_disabled
        ):
            raise TikTokPostingError(
                "TikTok Duet is unavailable "
                "for this creator."
            )

        if (
            allow_stitch
            and creator.stitch_disabled
        ):
            raise TikTokPostingError(
                "TikTok Stitch is unavailable "
                "for this creator."
            )

        if (
            video_cover_timestamp_ms < 0
            or video_cover_timestamp_ms > (
                creator.max_video_post_duration_sec
                * 1000
            )
        ):
            raise TikTokPostingError(
                "TikTok cover timestamp is invalid."
            )

        body = {
            "post_info": {
                "title": title,
                "privacy_level": privacy_level,
                "disable_duet":
                    not allow_duet,
                "disable_comment":
                    not allow_comment,
                "disable_stitch":
                    not allow_stitch,
                "video_cover_timestamp_ms":
                    video_cover_timestamp_ms,
                "brand_content_toggle":
                    brand_content_toggle,
                "brand_organic_toggle":
                    brand_organic_toggle,
                "is_aigc":
                    is_aigc,
            },
            "source_info": {
                "source": "FILE_UPLOAD",
                "video_size":
                    plan.video_size,
                "chunk_size":
                    plan.chunk_size,
                "total_chunk_count":
                    plan.total_chunk_count,
            },
        }

        data = _post_json_with_auth_retry(
            url=TIKTOK_VIDEO_INIT_URL,
            body=body,
            integration_key=integration_key,
            client=client,
        )

        publish_id = data.get(
            "publish_id"
        )

        upload_url = data.get(
            "upload_url"
        )

        if (
            not isinstance(publish_id, str)
            or not publish_id
        ):
            raise TikTokPostingError(
                "TikTok video init response is missing publish_id."
            )

        if (
            not isinstance(upload_url, str)
            or not upload_url
        ):
            raise TikTokPostingError(
                "TikTok video init response is missing upload_url."
            )

        parsed = urlparse(upload_url)

        hostname = (
            parsed.hostname or ""
        ).lower()

        if (
            parsed.scheme != "https"
            or not (
                hostname == "tiktokapis.com"
                or hostname.endswith(
                    ".tiktokapis.com"
                )
            )
        ):
            raise TikTokPostingError(
                "TikTok returned an invalid upload URL."
            )

        return TikTokVideoPublishInit(
            publish_id=publish_id,
            upload_url=upload_url,
            upload_plan=plan,
        )

    finally:
        if owns_client:
            client.close()


def upload_video_file(
    *,
    video_path: str | Path,
    upload_url: str,
    upload_plan: TikTokVideoUploadPlan,
    client: httpx.Client | None = None,
) -> None:
    """
    Upload a local video sequentially to TikTok's one-hour upload URL.

    Intermediate chunks must return HTTP 206.
    The final chunk must return HTTP 201.
    """

    path = Path(video_path)

    current_plan = build_video_upload_plan(
        path
    )

    if current_plan != upload_plan:
        raise TikTokPostingError(
            "TikTok video changed after upload initialization."
        )

    parsed = urlparse(upload_url)

    hostname = (
        parsed.hostname or ""
    ).lower()

    if (
        parsed.scheme != "https"
        or not (
            hostname == "tiktokapis.com"
            or hostname.endswith(
                ".tiktokapis.com"
            )
        )
    ):
        raise TikTokPostingError(
            "TikTok upload URL is invalid."
        )

    owns_client = client is None

    if client is None:
        client = httpx.Client(
            timeout=httpx.Timeout(120.0)
        )

    try:
        with path.open("rb") as handle:
            for index in range(
                upload_plan.total_chunk_count
            ):
                start = (
                    index
                    * upload_plan.chunk_size
                )

                is_final = (
                    index
                    == upload_plan.total_chunk_count - 1
                )

                if is_final:
                    length = (
                        upload_plan.video_size
                        - start
                    )
                else:
                    length = (
                        upload_plan.chunk_size
                    )

                chunk = handle.read(length)

                if len(chunk) != length:
                    raise TikTokPostingError(
                        "TikTok video could not be read completely."
                    )

                end = (
                    start
                    + length
                    - 1
                )

                try:
                    response = client.put(
                        upload_url,
                        headers={
                            "Content-Type":
                                upload_plan.mime_type,
                            "Content-Length":
                                str(length),
                            "Content-Range":
                                (
                                    f"bytes {start}-{end}/"
                                    f"{upload_plan.video_size}"
                                ),
                        },
                        content=chunk,
                    )
                except httpx.HTTPError as exc:
                    raise TikTokPostingError(
                        "TikTok video upload request failed."
                    ) from exc

                expected_status = (
                    201
                    if is_final
                    else 206
                )

                if (
                    response.status_code
                    != expected_status
                ):
                    raise TikTokPostingError(
                        "TikTok video upload returned "
                        "an unexpected HTTP status."
                    )

    finally:
        if owns_client:
            client.close()


def fetch_publish_status(
    *,
    publish_id: str,
    integration_key: str | None = None,
    client: httpx.Client | None = None,
) -> TikTokPublishStatus:
    if not publish_id:
        raise TikTokPostingError(
            "TikTok publish_id is missing."
        )

    owns_client = client is None

    if client is None:
        client = httpx.Client(
            timeout=httpx.Timeout(15.0)
        )

    try:
        data = _post_json_with_auth_retry(
            url=TIKTOK_STATUS_URL,
            body={
                "publish_id": publish_id,
            },
            integration_key=integration_key,
            client=client,
        )

        status = data.get("status")

        if not isinstance(status, str) or not status:
            raise TikTokPostingError(
                "TikTok status response is invalid."
            )

        fail_reason = data.get(
            "fail_reason",
            "",
        )

        if not isinstance(fail_reason, str):
            fail_reason = ""

        raw_post_ids = data.get(
            "publicaly_available_post_id",
            [],
        )

        if not isinstance(raw_post_ids, list):
            raw_post_ids = []

        post_ids = []

        for value in raw_post_ids:
            if (
                isinstance(value, int)
                and not isinstance(value, bool)
            ):
                post_ids.append(value)

        uploaded_bytes = data.get(
            "uploaded_bytes"
        )

        if (
            not isinstance(uploaded_bytes, int)
            or isinstance(uploaded_bytes, bool)
        ):
            uploaded_bytes = None

        return TikTokPublishStatus(
            status=status,
            fail_reason=fail_reason,
            publicly_available_post_ids=tuple(
                post_ids
            ),
            uploaded_bytes=uploaded_bytes,
        )

    finally:
        if owns_client:
            client.close()
