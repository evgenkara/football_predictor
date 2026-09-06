"""Explicit refresh-token acquisition; no onboarding or runtime registration."""
import http.client
import json
import math
import ssl
import time
from dataclasses import dataclass
from threading import Lock
from typing import Protocol
from urllib.parse import urlencode

from .config import YouTubeConfig
from .errors import Phase, YouTubeFailure, map_failure
from .tokens import OAuthToken

OAUTH_HOST = "oauth2.googleapis.com"
OAUTH_PATH = "/token"
MAX_RESPONSE_BYTES = 65536


@dataclass(frozen=True, repr=False)
class GoogleOAuthTokenResponse:
    access_token: str
    expires_in: int

    def __repr__(self):
        return "GoogleOAuthTokenResponse(<redacted>)"


class GoogleOAuthTransport(Protocol):
    def refresh(self, config: YouTubeConfig) -> GoogleOAuthTokenResponse | YouTubeFailure:
        ...


class GoogleOAuthHTTPTransport:
    """One bounded HTTPS POST; stdlib ignores proxies and does not retry/redirect."""

    def __init__(self, *, timeout_seconds=10, connection_factory=http.client.HTTPSConnection):
        if (type(timeout_seconds) not in (int, float) or not math.isfinite(timeout_seconds)
                or timeout_seconds <= 0):
            raise map_failure(YouTubeFailure(Phase.TOKEN, configuration=True))
        self._timeout = timeout_seconds
        self._connection_factory = connection_factory

    def __repr__(self):
        return "GoogleOAuthHTTPTransport(<redacted>)"

    def refresh(self, config):
        config.validate()
        connection = None
        status = None
        try:
            body = urlencode({"client_id": config.client_id,
                              "client_secret": config.client_secret,
                              "refresh_token": config.refresh_token,
                              "grant_type": "refresh_token"}).encode("ascii")
            connection = self._connection_factory(
                OAUTH_HOST, timeout=self._timeout, context=ssl.create_default_context())
            connection.set_debuglevel(0)
            connection.request("POST", OAUTH_PATH, body=body, headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Content-Length": str(len(body)), "Accept": "application/json",
            })
            response = connection.getresponse()
            status = response.status
            if type(status) is not int or not 100 <= status <= 599:
                status = None
                return YouTubeFailure(Phase.TOKEN, network=True)
            # These statuses are authoritative even when the body is unavailable.
            if status in (401, 403, 408, 429) or status >= 500:
                return YouTubeFailure(Phase.TOKEN, status)
            length = response.getheader("Content-Length")
            if length is not None and (not length.isascii() or not length.isdigit()
                                       or len(length) > 10 or int(length) > MAX_RESPONSE_BYTES):
                return YouTubeFailure(Phase.TOKEN, status, network=True)
            raw = response.read(MAX_RESPONSE_BYTES + 1)
            if len(raw) > MAX_RESPONSE_BYTES or length is not None and int(length) != len(raw):
                return YouTubeFailure(Phase.TOKEN, status, network=True)
            if response.getheader("Content-Type", "").split(";", 1)[0].strip().lower() != "application/json":
                return YouTubeFailure(Phase.TOKEN, status, network=True)
            payload = json.loads(raw)
            if not isinstance(payload, dict):
                return YouTubeFailure(Phase.TOKEN, status, network=True)
            if status == 200 and "error" not in payload:
                lifetime = payload.get("expires_in")
                if (payload.get("token_type") != "Bearer" or type(lifetime) is not int
                        or not 30 < lifetime <= 2147483647):
                    return YouTubeFailure(Phase.TOKEN, status, network=True)
                # Validate the access-token grammar without retaining the payload.
                token = OAuthToken(payload.get("access_token"), lifetime)
                token.validate(0)
                return GoogleOAuthTokenResponse(token.value, lifetime)
            error = payload.get("error")
            if status == 400 and isinstance(error, str) and error in (
                    "invalid_grant", "invalid_client", "unauthorized_client"):
                return YouTubeFailure(Phase.TOKEN, status, configuration=True)
            if 400 <= status < 500 and isinstance(error, str) and error:
                return YouTubeFailure(Phase.TOKEN, status)
        except Exception:
            # Return outside the handler: no provider exception chain is retained.
            pass
        finally:
            if connection is not None:
                try:
                    connection.close()
                except Exception:
                    pass
        # network=True also denotes unavailable/malformed refresh responses.
        return YouTubeFailure(Phase.TOKEN, status, network=True)


class GoogleRefreshTokenProvider:
    """Process-local cache, serialized refresh, no persistence or hidden retries."""

    def __init__(self, *, config: YouTubeConfig, transport: GoogleOAuthTransport, clock=time.time):
        config.validate()
        self._config = config
        self._transport = transport
        self._clock = clock
        self._cached = None
        self._lock = Lock()

    def __repr__(self):
        return "GoogleRefreshTokenProvider(<redacted>)"

    def get_token(self) -> OAuthToken | YouTubeFailure:
        with self._lock:
            try:
                now = self._clock()
                if self._cached is not None and now + 30 < self._cached.expires_at:
                    self._cached.validate(now)
                    return self._cached
                self._cached = None
                result = self._transport.refresh(self._config)
                if isinstance(result, YouTubeFailure):
                    return YouTubeFailure(Phase.TOKEN, result.http_status,
                                          network=result.network, configuration=result.configuration)
                if isinstance(result, GoogleOAuthTokenResponse):
                    now = self._clock()
                    if type(result.expires_in) is int and 30 < result.expires_in <= 2147483647:
                        token = OAuthToken(result.access_token, now + result.expires_in)
                        token.validate(now)
                        self._cached = token
                        return token
            except Exception:
                pass
        return YouTubeFailure(Phase.TOKEN, network=True)


def create_live_youtube_token_provider(config: YouTubeConfig, *, timeout_seconds=10):
    """Validate saved credentials and construct explicitly; performs no network IO."""
    config.validate()
    return GoogleRefreshTokenProvider(
        config=config, transport=GoogleOAuthHTTPTransport(timeout_seconds=timeout_seconds))
