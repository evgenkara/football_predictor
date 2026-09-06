"""Single-attempt Graph HTTPS transport. No proxy env, redirects, retries or logging."""

import http.client
import json
import math
import ssl
from dataclasses import replace
from typing import Callable
from urllib.parse import urlencode

from content_engine.delivery.errors import AdapterConfigurationError
from content_engine.delivery.staging import validate_https_url

from .client import FacebookPageProfile, FacebookPost, FacebookRequest
from .config import FacebookConfig
from .errors import FacebookFailure, Operation


GRAPH_HOST = "graph.facebook.com"
MAX_RESPONSE_BYTES = 1_048_576


class FacebookHTTPTransport:
    """Only execute() creates a connection. connection_factory is an offline test seam."""

    def __init__(self, *, timeout_seconds: float,
                 connection_factory: Callable = http.client.HTTPSConnection):
        if (type(timeout_seconds) not in (float, int) or not math.isfinite(timeout_seconds)
                or timeout_seconds <= 0):
            raise AdapterConfigurationError("Facebook HTTP timeout must be finite and positive.")
        self.timeout_seconds = timeout_seconds
        self._connection_factory = connection_factory

    def execute(self, request: FacebookRequest, *, config: FacebookConfig):
        config.validate()
        connection = None
        submitted = False
        status = None
        publishing = request.operation == Operation.PUBLISH_IMAGE
        try:
            method, path, body = self._serialize(request, config)
            connection = self._connection_factory(
                GRAPH_HOST, timeout=self.timeout_seconds, context=ssl.create_default_context(),
            )
            connection.set_debuglevel(0)
            # request() may send bytes before raising; no automatic retry is safe.
            submitted = True
            connection.request(method, path, body=body, headers={
                "Authorization": f"Bearer {config.page_access_token}",
                "Accept": "application/json",
                "Content-Type": "application/x-www-form-urlencoded",
            })
            response = connection.getresponse()
            status = response.status
            if type(status) is not int or not 100 <= status <= 599:
                raise ValueError("Invalid Facebook HTTP status.")
            raw = response.read(MAX_RESPONSE_BYTES + 1)
            if len(raw) > MAX_RESPONSE_BYTES:
                raise ValueError("Facebook response exceeds limit.")
            payload = json.loads(raw)
            if not isinstance(payload, dict):
                raise ValueError("Facebook response must be an object.")
            if "error" in payload or not 200 <= status < 300:
                failure = FacebookFailure.from_graph(payload, operation=request.operation, http_status=status)
                # A structured 4xx rejection (except timeout) confirms non-publication.
                # 5xx, redirects and contradictory success/error bodies do not.
                reliable_rejection = (
                    isinstance(payload.get("error"), dict) and failure.code is not None
                    and 400 <= status < 500 and status != 408
                    and "id" not in payload and "post_id" not in payload
                )
                return replace(failure, ambiguous_publish=publishing and not reliable_rejection)
            if request.operation == Operation.PROFILE:
                profile = FacebookPageProfile(payload.get("id"), payload.get("name"))
                if profile.id != config.page_id:
                    raise ValueError("Facebook Page ID mismatch.")
                return profile
            return FacebookPost(payload.get("id"))
        except (OSError, http.client.HTTPException):
            failure = FacebookFailure(operation=request.operation, http_status=status, network_failure=True)
        except Exception:
            failure = FacebookFailure(operation=request.operation, http_status=status)
        finally:
            if connection is not None:
                try:
                    connection.close()
                except Exception:
                    pass  # Do not discard a confirmed photo ID due to cleanup failure.
        return replace(failure, ambiguous_publish=publishing and submitted, request_started=submitted)

    @staticmethod
    def _serialize(request, config):
        config.validate()
        root = f"/{config.api_version}/{config.page_id}"
        if request.operation == Operation.PROFILE:
            return "GET", root + "?" + urlencode({"fields": "id,name"}), None
        if request.operation == Operation.PUBLISH_IMAGE:
            validate_https_url(request.image_url)
            if not isinstance(request.caption, str):
                raise ValueError("Facebook caption must be text.")
            body = urlencode({"url": request.image_url, "caption": request.caption,
                              "published": "true"}).encode("utf-8")
            return "POST", root + "/photos", body
        raise ValueError("Unsupported Facebook operation.")
