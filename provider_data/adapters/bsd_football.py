from __future__ import annotations

import json
import os
from dataclasses import dataclass
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


BASE_URL = "https://sports.bzzoiro.com/api/v2"


@dataclass(frozen=True)
class BSDResponse:
    status: int | None
    payload: object | None
    headers: dict
    raw: bytes
    error: str = ""


class BSDClient:
    def __init__(
        self,
        *,
        api_key=None,
        timeout=30,
    ):
        self.api_key = (
            api_key
            or os.environ.get(
                "BSD_API_KEY"
            )
        )

        if not self.api_key:
            raise RuntimeError(
                "BSD_API_KEY is missing"
            )

        self.timeout = timeout

    def get(
        self,
        path,
        *,
        params=None,
    ):
        if not path.startswith("/"):
            path = "/" + path

        url = BASE_URL + path

        if params:
            query = urlencode(
                {
                    k: v
                    for k, v
                    in params.items()
                    if v is not None
                }
            )

            if query:
                url += "?" + query

        request = Request(
            url,
            headers={
                "Authorization": (
                    f"Token {self.api_key}"
                ),
                "Accept": (
                    "application/json"
                ),
                "User-Agent": (
                    "Magicscore-"
                    "ProviderData/1.0"
                ),
            },
            method="GET",
        )

        # Archive and live/enrichment clients share one provider-wide
        # start-time limiter in the paid contemporary-data mode.
        # The archive runner already uses this pacer for direct HTTP.
        if os.getenv("MAGICSCORE_BSD_UNIFIED_PACING", "0") == "1":
            from provider_data.archive_pacing import wait_bsd_archive_slot
            wait_bsd_archive_slot()

        try:
            with urlopen(
                request,
                timeout=self.timeout,
            ) as response:
                raw = response.read()

                payload = self._decode(
                    raw
                )

                return BSDResponse(
                    status=response.status,
                    payload=payload,
                    headers=self._headers(
                        response.headers
                    ),
                    raw=raw,
                )

        except HTTPError as exc:
            raw = exc.read()

            return BSDResponse(
                status=exc.code,
                payload=self._decode(
                    raw
                ),
                headers=self._headers(
                    exc.headers
                ),
                raw=raw,
                error=raw.decode(
                    "utf-8",
                    errors="replace",
                )[:2000],
            )

        except URLError as exc:
            return BSDResponse(
                status=None,
                payload=None,
                headers={},
                raw=b"",
                error=str(exc),
            )

    @staticmethod
    def _decode(raw):
        if not raw:
            return None

        try:
            return json.loads(
                raw.decode("utf-8")
            )
        except Exception:
            return None

    @staticmethod
    def _headers(headers):
        if not headers:
            return {}

        allowed = {
            "content-type",
            "etag",
            "last-modified",
            "retry-after",
            "ratelimit",
            "ratelimit-policy",
            "x-ratelimit-limit",
            "x-ratelimit-remaining",
            "x-ratelimit-reset",
        }

        return {
            str(k): str(v)
            for k, v in headers.items()
            if str(k).lower()
            in allowed
        }
