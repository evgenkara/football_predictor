"""OAuth token contract; acquisition lives in the explicit oauth provider module."""
import re
from dataclasses import dataclass
from typing import Protocol

from .errors import Phase, YouTubeFailure, map_failure


@dataclass(frozen=True, repr=False)
class OAuthToken:
    value: str
    expires_at: float

    def __repr__(self):
        return "OAuthToken(<redacted>)"

    def validate(self, now: float):
        if (not isinstance(self.value, str)
                or re.fullmatch(r"[A-Za-z0-9._~+/=-]{1,8192}", self.value) is None
                or type(self.expires_at) not in (int, float)
                or not now + 30 < self.expires_at < float("inf")):
            raise map_failure(YouTubeFailure(Phase.TOKEN, configuration=True))


class TokenProvider(Protocol):
    def get_token(self) -> OAuthToken | YouTubeFailure:
        """Return a fresh access token, refreshing if needed, or safe TOKEN failure.

        Rejected refresh credentials: configuration=True. Network/5xx: transient.
        Implementations must never expose raw exceptions, OAuth bodies or secrets.
        The production refresh implementation is explicitly constructed in oauth.
        """


class RecordingTokenProvider:
    def get_token(self):
        return OAuthToken("offline-synthetic-access", 253402300799.0)
