"""Conservative, redacted failure mapping into the CP-004/005 taxonomy."""

from dataclasses import dataclass
from enum import Enum
import re
from typing import Mapping

from content_engine.delivery.errors import (
    AdapterConfigurationError, AdapterPermanentError, AdapterTransientError,
    AdapterUncertainError,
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
    ambiguous_publish: bool = False
    container_id: str | None = None

    def __post_init__(self):
        # Keep only bounded, typed diagnostics. Never retain provider messages,
        # response bodies, request URLs, headers, or arbitrary Graph type strings.
        for name in ("http_status", "code", "error_subcode"):
            value = getattr(self, name)
            if type(value) is not int or not 0 <= value <= 2**31 - 1:
                object.__setattr__(self, name, None)
        if self.graph_type not in ("OAuthException", "GraphMethodException"):
            object.__setattr__(self, "graph_type", None)
        for name in ("network_failure", "is_transient", "ambiguous_publish"):
            object.__setattr__(self, name, getattr(self, name) is True)
        if not isinstance(self.operation, FailureOperation):
            object.__setattr__(self, "operation", FailureOperation.PUBLISHING)
        if not isinstance(self.container_id, str) or not re.fullmatch(r"[0-9]{1,64}", self.container_id):
            object.__setattr__(self, "container_id", None)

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
        # Serialize only validated fields, never provider text or the full object.
        diagnostics = [f"classification={self.classification}"]
        for label, value in (("http_status", failure.http_status), ("code", failure.code),
                             ("subcode", failure.error_subcode)):
            if value is not None:
                diagnostics.append(f"{label}={value}")
        diagnostics.append(f"is_transient={str(failure.is_transient).lower()}")
        if failure.container_id is not None:
            diagnostics.append(f"container_id={failure.container_id}")
        super().__init__(f"Instagram {failure.operation.value} failed ({', '.join(diagnostics)}).")


class InstagramConfigurationError(_InstagramError, AdapterConfigurationError):
    pass


class InstagramTransientError(_InstagramError, AdapterTransientError):
    pass


class InstagramPermanentError(_InstagramError, AdapterPermanentError):
    pass


class InstagramUncertainError(_InstagramError, AdapterUncertainError):
    pass


def map_failure(failure: InstagramFailure):
    if failure.ambiguous_publish:
        return InstagramUncertainError(failure)
    if failure.http_status in (401, 403):
        return InstagramConfigurationError(failure)
    if (failure.network_failure or failure.is_transient
            or failure.http_status in (408, 429)
            or failure.http_status is not None and 500 <= failure.http_status < 600):
        return InstagramTransientError(failure)
    # Confirmed Graph auth/permission signals; never classify by OAuthException
    # type alone, since Graph also uses that type for deterministic input errors.
    if failure.code in (10, 190, 200):
        return InstagramConfigurationError(failure)
    return InstagramPermanentError(failure)
