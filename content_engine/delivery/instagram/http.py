"""Single-attempt HTTPS transport. No redirects, proxy environment or wire logging."""

import http.client
import json
import math
import re
import ssl
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import Callable
from urllib.parse import urlencode

from content_engine.delivery.errors import AdapterConfigurationError
from content_engine.delivery.staging import validate_https_url

from .client import AccountProfile, Container, ContainerStatus, InstagramRequest, Operation, PublishedMedia
from .config import InstagramConfig
from .errors import FailureOperation, InstagramFailure
from .tokens import LongLivedToken


GRAPH_HOST = "graph.instagram.com"
MAX_RESPONSE_BYTES = 1_048_576


def _identifier(value):
    if not isinstance(value, str) or re.fullmatch(r"[0-9]{1,64}", value) is None:
        raise ValueError("Invalid Instagram identifier.")
    return value


class InstagramHTTPTransport:
    """A connection is created only by execute(), never during construction.

    connection_factory is an offline test seam, not an alternate runtime host.
    http.client performs neither redirects nor retries and has no logger. TLS
    verification is explicit; debuglevel is forced to zero on every connection.
    """

    def __init__(self, *, timeout_seconds: float,
                 connection_factory: Callable = http.client.HTTPSConnection,
                 clock: Callable = lambda: datetime.now(timezone.utc)):
        if (isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (float, int))
                or not math.isfinite(timeout_seconds) or timeout_seconds <= 0):
            raise AdapterConfigurationError("Instagram HTTP timeout must be finite and positive.")
        self.timeout_seconds = timeout_seconds
        self._connection_factory = connection_factory
        self._clock = clock

    def execute(self, request: InstagramRequest, *, config: InstagramConfig):
        config.validate()
        operation = (FailureOperation.TOKEN_REFRESH if request.operation == Operation.REFRESH
                     else FailureOperation.PUBLISHING)
        connection = None
        submitted = False
        status = None
        try:
            method, path, body, token = self._serialize(request, config)
            connection = self._connection_factory(
                GRAPH_HOST, timeout=self.timeout_seconds, context=ssl.create_default_context()
            )
            connection.set_debuglevel(0)
            # Once request() starts, exceptions cannot prove that no bytes were sent.
            submitted = True
            connection.request(method, path, body=body, headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/json",
                "Content-Type": "application/x-www-form-urlencoded",
            })
            response = connection.getresponse()
            status = response.status
            raw = response.read(MAX_RESPONSE_BYTES + 1)
            if len(raw) > MAX_RESPONSE_BYTES:
                raise ValueError("Instagram response exceeds limit.")
            payload = json.loads(raw)
            if not isinstance(payload, dict):
                raise ValueError("Instagram response must be an object.")
            if "error" in payload or not 200 <= status < 300:
                failure = InstagramFailure.from_graph(payload, http_status=status, operation=operation)
                # 5xx/408 and unstructured responses cannot prove publish rejection.
                graph_error = payload.get("error")
                reliable_rejection = (
                    isinstance(graph_error, dict) and type(graph_error.get("code")) is int
                    and 400 <= status < 500 and status != 408 and "id" not in payload
                )
                return replace(failure, ambiguous_publish=(
                    request.operation == Operation.PUBLISH and not reliable_rejection
                ))
            return self._parse(request.operation, payload)
        except (OSError, http.client.HTTPException):
            result = InstagramFailure(http_status=status, network_failure=True, operation=operation)
        except Exception:
            # Includes malformed JSON, invalid shapes and unexpected injected IO
            # failures. Never return or chain the original exception/response.
            result = InstagramFailure(http_status=status, operation=operation)
        finally:
            if connection is not None:
                try:
                    connection.close()
                except Exception:
                    pass  # A close error must not discard a confirmed publish ID.
        return replace(result, ambiguous_publish=request.operation == Operation.PUBLISH and submitted)

    @staticmethod
    def _serialize(request, config):
        root = f"/{config.api_version}"
        user_id = _identifier(config.user_id)
        token = config.access_token
        params = {}
        body = None
        method = "GET"
        if request.operation == Operation.PROFILE:
            path = f"{root}/me"
            params = {"fields": "user_id,username"}
        elif request.operation in (Operation.IMAGE, Operation.VIDEO, Operation.CAROUSEL):
            method, path = "POST", f"{root}/{user_id}/media"
            fields = {}
            if request.operation == Operation.CAROUSEL:
                if not 2 <= len(request.children) <= 10:
                    raise ValueError("Invalid carousel size.")
                fields = {"media_type": "CAROUSEL",
                          "children": ",".join(_identifier(child) for child in request.children)}
            else:
                validate_https_url(request.media_url)
                if request.operation == Operation.IMAGE:
                    fields["image_url"] = request.media_url
                else:
                    fields.update(video_url=request.media_url,
                                  media_type="VIDEO" if request.is_carousel_item else "REELS")
                if request.is_carousel_item:
                    fields["is_carousel_item"] = "true"
            if not request.is_carousel_item:
                fields["caption"] = request.caption
            body = urlencode(fields).encode("utf-8")
        elif request.operation == Operation.STATUS:
            path = f"{root}/{_identifier(request.container_id)}"
            params = {"fields": "status_code"}
        elif request.operation == Operation.PUBLISH:
            method, path = "POST", f"{root}/{user_id}/media_publish"
            body = urlencode({"creation_id": _identifier(request.container_id)}).encode("utf-8")
        elif request.operation == Operation.REFRESH:
            # Token lifecycle has a documented fixed, unversioned route. This is
            # not a fallback to an implicit Graph data API version. Its documented
            # access_token parameter is the sole query-token exception; the stdlib
            # connection never logs this path and redirects are never followed.
            if not isinstance(request.refresh_token, LongLivedToken):
                raise ValueError("A long-lived token is required.")
            path = "/refresh_access_token"
            token = request.refresh_token.value
            params = {"grant_type": "ig_refresh_token", "access_token": token}
        else:
            raise ValueError("Unsupported Instagram operation.")
        if params:
            path += "?" + urlencode(params)
        return method, path, body, token

    def _parse(self, operation, payload):
        if operation == Operation.PROFILE:
            user_id = _identifier(payload.get("user_id"))
            username = payload.get("username")
            if not isinstance(username, str) or re.fullmatch(r"[A-Za-z0-9_.]{1,30}", username) is None:
                raise ValueError("Invalid profile response.")
            return AccountProfile(user_id, username)
        if operation == Operation.STATUS:
            return ContainerStatus.parse(payload.get("status_code"))
        if operation == Operation.REFRESH:
            value, seconds = payload.get("access_token"), payload.get("expires_in")
            if (not isinstance(value, str) or not value.strip()
                    or type(seconds) is not int or not 0 < seconds <= 366 * 86400
                    or payload.get("token_type") != "bearer"):
                raise ValueError("Invalid refresh response.")
            issued_at = self._clock()
            return LongLivedToken(value, issued_at, issued_at + timedelta(seconds=seconds))
        identifier = _identifier(payload.get("id"))
        return PublishedMedia(identifier) if operation == Operation.PUBLISH else Container(identifier)
