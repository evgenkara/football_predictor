"""Typed Instagram operations over an explicitly injected transport."""

import hashlib
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import Enum
from typing import Protocol

from content_engine.delivery.errors import AdapterCapabilityError, AdapterConfigurationError
from content_engine.delivery.staging import validate_https_url

from .config import InstagramConfig
from .errors import FailureOperation, InstagramFailure, map_failure
from .tokens import LongLivedToken, TokenRefreshPolicy


class ContainerStatus(str, Enum):
    IN_PROGRESS = "IN_PROGRESS"
    FINISHED = "FINISHED"
    ERROR = "ERROR"
    EXPIRED = "EXPIRED"
    PUBLISHED = "PUBLISHED"

    @classmethod
    def parse(cls, value):
        for status in cls:
            if value == status.value:
                return status
        raise map_failure(InstagramFailure())


class Operation(str, Enum):
    PROFILE = "profile"
    IMAGE = "image"
    VIDEO = "video"
    CAROUSEL = "carousel"
    STATUS = "status"
    PUBLISH = "publish"
    REFRESH = "refresh"


@dataclass(frozen=True)
class InstagramRequest:
    operation: Operation
    # All request values are private to transport, including signed media URLs.
    media_url: str | None = field(default=None, repr=False)
    caption: str = field(default="", repr=False)
    is_carousel_item: bool = field(default=False, repr=False)
    children: tuple[str, ...] = field(default=(), repr=False)
    container_id: str | None = field(default=None, repr=False)
    refresh_token: LongLivedToken | None = field(default=None, repr=False)


@dataclass(frozen=True)
class AccountProfile:
    user_id: str
    username: str


@dataclass(frozen=True)
class Container:
    id: str


@dataclass(frozen=True)
class PublishedMedia:
    id: str


class InstagramTransport(Protocol):
    def execute(self, request: InstagramRequest, *, config: InstagramConfig) -> (
        AccountProfile | Container | ContainerStatus | PublishedMedia | LongLivedToken | InstagramFailure
    ):
        """Return typed data or sanitized failure; never retain/log credentials.

        Future HTTP transport owns graph.instagram.com, versioning and endpoint
        serialization. Refresh uses the explicitly supplied long-lived token.
        """


class InstagramClient:
    def __init__(self, config: InstagramConfig, *, transport: InstagramTransport):
        config.validate()
        self._config = config
        self._transport = transport

    def _call(self, operation, expected, **arguments):
        failure_operation = (FailureOperation.TOKEN_REFRESH if operation == Operation.REFRESH
                             else FailureOperation.PUBLISHING)
        # Raise outside the except blocks so raw exception context (which may
        # contain a token-bearing URL) cannot escape or be logged by CP-005.
        try:
            result = self._transport.execute(
                InstagramRequest(operation, **arguments), config=self._config
            )
        except OSError:
            result = InstagramFailure(network_failure=True, ambiguous_publish=operation == Operation.PUBLISH)
        except Exception:
            result = InstagramFailure(ambiguous_publish=operation == Operation.PUBLISH)
        if isinstance(result, InstagramFailure):
            raise map_failure(replace(result, operation=failure_operation,
                                      ambiguous_publish=result.ambiguous_publish or (
                                          operation == Operation.PUBLISH and result.network_failure
                                      ),
                                      container_id=arguments.get("container_id")))
        if not isinstance(result, expected):
            raise map_failure(InstagramFailure(operation=failure_operation,
                                               ambiguous_publish=operation == Operation.PUBLISH,
                                               container_id=arguments.get("container_id")))
        return result

    def get_account_profile(self) -> AccountProfile:
        return self._call(Operation.PROFILE, AccountProfile)

    def create_image_container(self, *, image_url: str, caption: str = "",
                               is_carousel_item: bool = False) -> Container:
        validate_https_url(image_url)
        return self._call(Operation.IMAGE, Container, media_url=image_url,
                          caption=caption, is_carousel_item=is_carousel_item)

    def create_video_container(self, *, video_url: str, caption: str = "",
                               is_carousel_item: bool = False) -> Container:
        """A standalone video is a Reel; a carousel video is a child container."""
        validate_https_url(video_url)
        return self._call(Operation.VIDEO, Container, media_url=video_url,
                          caption=caption, is_carousel_item=is_carousel_item)

    def create_carousel_container(self, *, children: tuple[Container, ...],
                                  caption: str = "") -> Container:
        children = tuple(children)
        if len(children) < 2 or any(not isinstance(child, Container) for child in children):
            raise AdapterCapabilityError("Carousel requires ordered child containers.")
        return self._call(Operation.CAROUSEL, Container,
                          children=tuple(child.id for child in children), caption=caption)

    def get_container_status(self, container: Container) -> ContainerStatus:
        return self._call(Operation.STATUS, ContainerStatus, container_id=container.id)

    def publish_container(self, container: Container) -> PublishedMedia:
        return self._call(Operation.PUBLISH, PublishedMedia, container_id=container.id)

    def refresh_long_lived_token(self, token: LongLivedToken, *, policy: TokenRefreshPolicy,
                                now: datetime) -> LongLivedToken:
        try:
            eligible = policy.eligible(token, now=now)
        except AdapterConfigurationError:
            eligible = False
        if not eligible:
            # Refresh failures remain distinguishable even before transport.
            raise map_failure(InstagramFailure(http_status=401, operation=FailureOperation.TOKEN_REFRESH))
        return self._call(Operation.REFRESH, LongLivedToken, refresh_token=token)


class RecordingInstagramTransport:
    """Deterministic offline fake. Records operation names only, never credentials.

    Fake IDs are input-derived, not remote idempotency guarantees. A refresh reply
    must be explicitly scripted; credentials are never fabricated as live tokens.
    """

    def __init__(self, *, status=ContainerStatus.FINISHED,
                 refresh_result: LongLivedToken | None = None,
                 failure: InstagramFailure | None = None):
        self._status = status
        self._refresh_result = refresh_result
        self._failure = failure
        self._operations: list[Operation] = []

    @property
    def operations(self):
        return tuple(self._operations)

    def execute(self, request: InstagramRequest, *, config: InstagramConfig):
        self._operations.append(request.operation)
        if self._failure is not None:
            return self._failure
        if request.operation == Operation.PROFILE:
            return AccountProfile("offline-account", "offline")
        if request.operation == Operation.STATUS:
            return self._status
        if request.operation == Operation.REFRESH:
            if self._refresh_result is None:
                return InstagramFailure(operation=FailureOperation.TOKEN_REFRESH)
            return self._refresh_result
        identity = (request.operation.value, request.media_url, request.caption,
                    request.is_carousel_item, request.children, request.container_id)
        digest = hashlib.sha256(repr(identity).encode()).hexdigest()
        if request.operation == Operation.PUBLISH:
            return PublishedMedia(f"offline:{digest}")
        return Container(f"offline:{digest}")


def create_live_instagram_client(config: InstagramConfig, *, timeout_seconds: float) -> InstagramClient:
    """Explicit opt-in construction only; no registry registration or HTTP call."""
    from .http import InstagramHTTPTransport

    config.validate()
    return InstagramClient(config, transport=InstagramHTTPTransport(timeout_seconds=timeout_seconds))
