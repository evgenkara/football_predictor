"""Typed Page operations independent of ORM, publication jobs and storage."""

import hashlib
import re
from dataclasses import dataclass, field, replace
from typing import Protocol

from content_engine.delivery.errors import AdapterConfigurationError
from content_engine.delivery.staging import validate_https_url

from .config import FacebookConfig
from .errors import FacebookFailure, Operation, map_failure


def validate_identifier(value):
    if not isinstance(value, str) or re.fullmatch(r"[0-9]{1,64}", value) is None:
        raise ValueError("Invalid Facebook identifier.")
    return value


@dataclass(frozen=True)
class FacebookRequest:
    operation: Operation
    image_url: str | None = field(default=None, repr=False)
    caption: str = field(default="", repr=False)

    def __post_init__(self):
        if not isinstance(self.operation, Operation):
            raise AdapterConfigurationError("Unsupported Facebook operation.")


@dataclass(frozen=True)
class FacebookPost:
    """Stable photo ID from /photos, not an inferred feed post ID."""

    id: str

    def __post_init__(self):
        validate_identifier(self.id)


@dataclass(frozen=True)
class FacebookPageProfile:
    id: str
    name: str = field(repr=False)

    def __post_init__(self):
        validate_identifier(self.id)
        if (not isinstance(self.name, str) or not self.name.strip() or len(self.name) > 1024
                or any(ord(char) < 32 for char in self.name)):
            raise ValueError("Invalid Facebook Page profile.")


class FacebookTransport(Protocol):
    def execute(self, request: FacebookRequest, *, config: FacebookConfig) -> (
        FacebookPageProfile | FacebookPost | FacebookFailure
    ):
        """Return typed data or sanitized failure; never log request values."""


class FacebookClient:
    def __init__(self, config: FacebookConfig, *, transport: FacebookTransport):
        config.validate()
        self._config = config
        self._transport = transport

    def _call(self, request, expected):
        publishing = request.operation == Operation.PUBLISH_IMAGE
        try:
            result = self._transport.execute(request, config=self._config)
        except OSError:
            result = FacebookFailure(network_failure=True, ambiguous_publish=publishing)
        except Exception:
            result = FacebookFailure(ambiguous_publish=publishing)
        # Raise outside handlers: arbitrary transport text must not enter the chain.
        if isinstance(result, FacebookFailure):
            raise map_failure(replace(result, operation=request.operation, ambiguous_publish=(
                result.ambiguous_publish or publishing and result.network_failure
                and result.request_started is not False
            )))
        valid = False
        try:
            if isinstance(result, expected):
                result.__post_init__()
                valid = not isinstance(result, FacebookPageProfile) or result.id == self._config.page_id
        except Exception:
            pass
        if not valid:
            raise map_failure(FacebookFailure(operation=request.operation, ambiguous_publish=publishing))
        return result

    def get_page_profile(self) -> FacebookPageProfile:
        return self._call(FacebookRequest(Operation.PROFILE), FacebookPageProfile)

    def publish_image(self, *, image_url: str, caption: str = "") -> FacebookPost:
        validate_https_url(image_url)
        if not isinstance(caption, str):
            raise AdapterConfigurationError("Facebook caption must be text.")
        return self._call(FacebookRequest(Operation.PUBLISH_IMAGE, image_url, caption), FacebookPost)


class RecordingFacebookTransport:
    """Offline fake; records operation names only. IDs provide no remote idempotency."""

    def __init__(self, *, failure: FacebookFailure | None = None):
        self._failure = failure
        self._operations: list[Operation] = []

    @property
    def operations(self):
        return tuple(self._operations)

    def execute(self, request: FacebookRequest, *, config: FacebookConfig):
        self._operations.append(request.operation)
        if self._failure is not None:
            return self._failure
        if request.operation == Operation.PROFILE:
            return FacebookPageProfile(config.page_id, "Offline Page")
        if request.operation == Operation.PUBLISH_IMAGE:
            identity = (config.page_id, request.image_url, request.caption)
            digest = hashlib.sha256(repr(identity).encode()).digest()[:16]
            return FacebookPost(str(int.from_bytes(digest, "big")))
        return FacebookFailure()


def create_live_facebook_client(config: FacebookConfig, *, timeout_seconds: float) -> FacebookClient:
    """Explicit construction only; does not execute HTTP or activate runtime."""
    from .http import FacebookHTTPTransport

    return FacebookClient(config, transport=FacebookHTTPTransport(timeout_seconds=timeout_seconds))
