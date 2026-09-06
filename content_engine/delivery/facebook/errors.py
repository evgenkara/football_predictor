"""Allowlisted diagnostics only; never retain provider text or exception context."""

from dataclasses import dataclass
from enum import Enum
from typing import Mapping

from content_engine.delivery.errors import (
    AdapterConfigurationError, AdapterPermanentError, AdapterTransientError, AdapterUncertainError,
)


class Operation(str, Enum):
    PROFILE = "profile"
    PUBLISH_IMAGE = "publish_image"


@dataclass(frozen=True)
class FacebookFailure:
    operation: Operation = Operation.PROFILE
    http_status: int | None = None
    code: int | None = None
    error_subcode: int | None = None
    is_transient: bool = False
    network_failure: bool = False
    ambiguous_publish: bool = False
    # Transport control only: False proves execute failed before request() began.
    request_started: bool | None = None

    def __post_init__(self):
        if not isinstance(self.operation, Operation):
            object.__setattr__(self, "operation", Operation.PROFILE)
        for name, low, high in (("http_status", 100, 599), ("code", 0, 2**31 - 1),
                                ("error_subcode", 0, 2**31 - 1)):
            value = getattr(self, name)
            if type(value) is not int or not low <= value <= high:
                object.__setattr__(self, name, None)
        for name in ("is_transient", "network_failure", "ambiguous_publish"):
            object.__setattr__(self, name, getattr(self, name) is True)
        if type(self.request_started) is not bool:
            object.__setattr__(self, "request_started", None)

    @classmethod
    def from_graph(cls, payload, *, operation, http_status):
        error = payload.get("error") if isinstance(payload, Mapping) else None
        error = error if isinstance(error, Mapping) else {}
        return cls(operation=operation, http_status=http_status, code=error.get("code"),
                   error_subcode=error.get("error_subcode"), is_transient=error.get("is_transient"))


class _FacebookError:
    def __init__(self, failure: FacebookFailure):
        self.failure = failure
        fields = [f"classification={self.classification}"]
        for name in ("http_status", "code", "error_subcode"):
            value = getattr(failure, name)
            if value is not None:
                fields.append(f"{name}={value}")
        fields.append(f"is_transient={str(failure.is_transient).lower()}")
        super().__init__(f"Facebook {failure.operation.value} failed ({', '.join(fields)}).")


class FacebookConfigurationError(_FacebookError, AdapterConfigurationError):
    pass


class FacebookPermanentError(_FacebookError, AdapterPermanentError):
    pass


class FacebookTransientError(_FacebookError, AdapterTransientError):
    pass


class FacebookUncertainError(_FacebookError, AdapterUncertainError):
    pass


def map_failure(failure: FacebookFailure):
    if failure.ambiguous_publish:
        return FacebookUncertainError(failure)
    if failure.http_status in (401, 403) or failure.code in (10, 102, 190, 200):
        return FacebookConfigurationError(failure)
    if (failure.network_failure or failure.is_transient or failure.http_status in (408, 429)
            or failure.http_status is not None and 500 <= failure.http_status <= 599):
        return FacebookTransientError(failure)
    return FacebookPermanentError(failure)
