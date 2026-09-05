"""In-memory long-lived token metadata and explicit refresh policy; no scheduler."""

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from content_engine.delivery.errors import AdapterConfigurationError


def require_aware(moment: datetime) -> None:
    if not isinstance(moment, datetime) or moment.utcoffset() is None:
        raise AdapterConfigurationError("Token timestamps must be timezone-aware.")


@dataclass(frozen=True)
class LongLivedToken:
    value: str = field(repr=False)
    issued_at: datetime
    expires_at: datetime | None = None

    def __post_init__(self):
        if not isinstance(self.value, str) or not self.value.strip():
            raise AdapterConfigurationError("A long-lived token is required.")
        require_aware(self.issued_at)
        if self.expires_at is not None:
            require_aware(self.expires_at)
            if self.expires_at <= self.issued_at:
                raise AdapterConfigurationError("Token expiry must follow issuance.")


@dataclass(frozen=True)
class TokenRefreshPolicy:
    # Explicit policy values: no unverified provider timing defaults.
    minimum_age: timedelta
    refresh_before: timedelta

    def __post_init__(self):
        if self.minimum_age < timedelta(0) or self.refresh_before <= timedelta(0):
            raise AdapterConfigurationError("Invalid token refresh policy durations.")

    def eligible(self, token: LongLivedToken, *, now: datetime) -> bool:
        require_aware(now)
        return (now >= token.issued_at + self.minimum_age
                and (token.expires_at is None or now < token.expires_at))

    def due(self, token: LongLivedToken, *, now: datetime) -> bool:
        return (self.eligible(token, now=now) and token.expires_at is not None
                and now >= token.expires_at - self.refresh_before)
