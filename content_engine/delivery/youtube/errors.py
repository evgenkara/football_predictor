"""Bounded diagnostics; provider payloads and exception text are never retained."""
from dataclasses import dataclass
from enum import Enum

from content_engine.delivery.errors import (
    AdapterConfigurationError, AdapterPermanentError, AdapterTransientError, AdapterUncertainError,
)


class Phase(str, Enum):
    TOKEN = "token"
    SESSION = "session"
    UPLOAD = "upload"


@dataclass(frozen=True)
class YouTubeFailure:
    phase: Phase
    http_status: int | None = None
    network: bool = False
    ambiguous: bool = False
    configuration: bool = False

    def __post_init__(self):
        if not isinstance(self.phase, Phase):
            object.__setattr__(self, "phase", Phase.SESSION)
        if type(self.http_status) is not int or not 100 <= self.http_status <= 599:
            object.__setattr__(self, "http_status", None)
        for name in ("network", "ambiguous", "configuration"):
            object.__setattr__(self, name, getattr(self, name) is True)


class _YouTubeError:
    def __init__(self, failure: YouTubeFailure):
        self.failure = failure
        super().__init__(f"YouTube {failure.phase.value}: {self.classification}; "
                         f"status={failure.http_status}")


class YouTubeConfigurationError(_YouTubeError, AdapterConfigurationError):
    pass


class YouTubeTransientError(_YouTubeError, AdapterTransientError):
    pass


class YouTubePermanentError(_YouTubeError, AdapterPermanentError):
    pass


class YouTubeUncertainError(_YouTubeError, AdapterUncertainError):
    pass


def map_failure(failure: YouTubeFailure):
    if failure.phase == Phase.UPLOAD and failure.ambiguous:
        return YouTubeUncertainError(failure)
    if failure.configuration or failure.http_status in (401, 403):
        return YouTubeConfigurationError(failure)
    if failure.network or failure.http_status in (408, 429) or (
        failure.http_status is not None and failure.http_status >= 500
    ):
        return YouTubeTransientError(failure)
    return YouTubePermanentError(failure)
