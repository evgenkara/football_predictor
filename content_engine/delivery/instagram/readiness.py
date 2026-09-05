"""Bounded container readiness checks, with no publish or retry orchestration."""

import math
from dataclasses import dataclass
from typing import Callable

from content_engine.delivery.errors import (
    AdapterConfigurationError, AdapterPermanentError, AdapterTransientError,
)

from .client import Container, ContainerStatus, InstagramClient
from .errors import InstagramFailure, map_failure


@dataclass(frozen=True)
class PollingPolicy:
    max_attempts: int = 5
    interval_seconds: float = 1
    timeout_seconds: float = 60

    def __post_init__(self):
        if type(self.max_attempts) is not int or not 1 <= self.max_attempts <= 100:
            raise AdapterConfigurationError("Polling requires 1 to 100 attempts.")
        for value in (self.interval_seconds, self.timeout_seconds):
            if (isinstance(value, bool) or not isinstance(value, (int, float))
                    or not math.isfinite(value) or value <= 0):
                raise AdapterConfigurationError("Polling durations must be finite and positive.")


def wait_until_ready(client: InstagramClient, container: Container, *, policy: PollingPolicy,
                     monotonic: Callable[[], float], sleeper: Callable[[float], None],
                     deadline: float | None = None) -> None:
    cutoff = monotonic() + policy.timeout_seconds
    if deadline is not None:
        cutoff = min(cutoff, deadline)
    for attempt in range(policy.max_attempts):
        if monotonic() >= cutoff:
            break
        status = client.get_container_status(container)
        if status is ContainerStatus.PUBLISHED:
            raise map_failure(InstagramFailure(ambiguous_publish=True, container_id=container.id))
        if status in (ContainerStatus.ERROR, ContainerStatus.EXPIRED):
            raise AdapterPermanentError("Instagram container processing failed or expired.")
        if status not in (ContainerStatus.FINISHED, ContainerStatus.IN_PROGRESS):
            raise AdapterPermanentError("Instagram container status is unknown.")
        if monotonic() >= cutoff:
            break
        if status is ContainerStatus.FINISHED:
            return
        if attempt + 1 < policy.max_attempts:
            sleeper(min(policy.interval_seconds, max(0, cutoff - monotonic())))
    raise AdapterTransientError("Instagram container readiness budget exhausted.")
