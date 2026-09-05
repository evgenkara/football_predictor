"""Conservative, redacted failure mapping into the CP-004/005 taxonomy."""

from dataclasses import dataclass
from enum import Enum
from typing import Mapping

from content_engine.delivery.errors import (
    AdapterConfigurationError, AdapterPermanentError, AdapterTransientError,
)


class FailureOperation(str, Enum):
    PUBLISHING = "publishing"
    TOKEN_REFRESH = "token_refresh"


@dataclass(frozen=True)
class InstagramFailure:
    http_status: int | None = None
    network_failure: bool = False
    graph_type: str | None = None
    code: int | None = None
    error_subcode: int | None = None
    is_transient: bool = False
    operation: FailureOperation = FailureOperation.PUBLISHING

    def __post_init__(self):
        # Keep only bounded, typed diagnostics. Never retain provider messages,
        # response bodies, request URLs, headers, or arbitrary Graph type strings.
        for name in ("http_status", "code", "error_subcode"):
            value = getattr(self, name)
            if type(value) is not int or not 0 <= value <= 2**31 - 1:
                object.__setattr__(self, name, None)
        if self.graph_type not in ("OAuthException", "GraphMethodException"):
            object.__setattr__(self, "graph_type", None)
        for name in ("network_failure", "is_transient"):
            object.__setattr__(self, name, getattr(self, name) is True)
        if not isinstance(self.operation, FailureOperation):
            object.__setattr__(self, "operation", FailureOperation.PUBLISHING)

    @classmethod
    def from_graph(cls, payload: Mapping, *, http_status=None,
                   operation=FailureOperation.PUBLISHING):
        error = payload.get("error", {}) if isinstance(payload, Mapping) else {}
        if not isinstance(error, Mapping):
            error = {}
        return cls(http_status=http_status, graph_type=error.get("type"),
                   code=error.get("code"), error_subcode=error.get("error_subcode"),
                   is_transient=error.get("is_transient"), operation=operation)


class _InstagramError:
    def __init__(self, failure: InstagramFailure):
        self.failure = failure
        super().__init__(f"Instagram {failure.operation.value} failed ({self.classification}).")


class InstagramConfigurationError(_InstagramError, AdapterConfigurationError):
    pass


class InstagramTransientError(_InstagramError, AdapterTransientError):
    pass


class InstagramPermanentError(_InstagramError, AdapterPermanentError):
    pass


def map_failure(failure: InstagramFailure):
    # Graph numeric codes/subcodes are retained for LIVE-001B's verified mapping.
    # Do not guess code-specific retry/credential semantics in this foundation.
    if failure.http_status == 401:
        return InstagramConfigurationError(failure)
    if (failure.network_failure or failure.is_transient
            or failure.http_status in (408, 429)
            or failure.http_status is not None and 500 <= failure.http_status < 600):
        return InstagramTransientError(failure)
    return InstagramPermanentError(failure)
