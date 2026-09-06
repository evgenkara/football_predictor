"""Lazy OAuth configuration. No dotenv, defaults, or credential persistence."""
import os
from dataclasses import dataclass
from typing import Mapping

from .errors import Phase, YouTubeFailure, map_failure


@dataclass(frozen=True, repr=False)
class YouTubeConfig:
    client_id: str
    client_secret: str
    refresh_token: str

    def __repr__(self):
        return "YouTubeConfig(<redacted>)"

    def validate(self):
        for value in (self.client_id, self.client_secret, self.refresh_token):
            if (not isinstance(value, str) or not value.strip() or len(value) > 8192
                    or any(ord(c) < 33 or ord(c) > 126 for c in value)):
                raise map_failure(YouTubeFailure(Phase.TOKEN, configuration=True))

    @classmethod
    def from_environment(cls, environ: Mapping[str, str] | None = None):
        values = os.environ if environ is None else environ
        return cls(*(values.get(name, "") for name in (
            "YOUTUBE_CLIENT_ID", "YOUTUBE_CLIENT_SECRET", "YOUTUBE_REFRESH_TOKEN")))
