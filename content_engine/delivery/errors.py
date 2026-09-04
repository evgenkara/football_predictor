"""Typed failures exposed by platform adapters to a future worker."""


class AdapterError(Exception):
    """Base class for failures at the provider-neutral adapter boundary."""

    retryable = False
    classification = "adapter"


class AdapterConfigurationError(AdapterError):
    """The requested adapter or its explicit configuration is unavailable."""

    classification = "configuration"


class AdapterCapabilityError(AdapterError):
    """The adapter does not support the package destination or media contract."""

    classification = "capability"


class AdapterTransientError(AdapterError):
    """A future transport failure for which retrying may be useful."""

    retryable = True
    classification = "transient"


class AdapterPermanentError(AdapterError):
    """A future remote rejection not useful to retry without changing input."""

    classification = "permanent"
