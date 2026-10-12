"""Explicit, lazy environment configuration using the project's os.environ style."""

import os
import re
from dataclasses import dataclass, field
from typing import Mapping

from content_engine.delivery.errors import AdapterConfigurationError


@dataclass(frozen=True, repr=False)
class InstagramConfig:
    access_token: str = field(repr=False)
    user_id: str = field(repr=False)
    api_version: str = field(repr=False)
    app_secret: str | None = field(default=None, repr=False)

    def __repr__(self):
        return "InstagramConfig(<redacted>)"

    def validate(self) -> None:
        if not isinstance(self.access_token, str) or not self.access_token.strip():
            raise AdapterConfigurationError("INSTAGRAM_ACCESS_TOKEN is required.")
        if not isinstance(self.user_id, str) or not re.fullmatch(r"[0-9]+", self.user_id):
            raise AdapterConfigurationError("INSTAGRAM_USER_ID must be numeric.")
        if not isinstance(self.api_version, str) or not re.fullmatch(r"v[0-9]+\.[0-9]+", self.api_version):
            raise AdapterConfigurationError("INSTAGRAM_API_VERSION must be explicit and versioned.")
        if self.app_secret is not None and (
            not isinstance(self.app_secret, str) or not self.app_secret.strip()
        ):
            raise AdapterConfigurationError("INSTAGRAM_APP_SECRET must be omitted or nonempty.")

    @classmethod
    def from_environment(cls, environ: Mapping[str, str] | None = None):
        # Called only by an explicit client composition root, never at import.
        values = os.environ if environ is None else environ
        config = cls(
            access_token=values.get("INSTAGRAM_ACCESS_TOKEN", ""),
            user_id=values.get("INSTAGRAM_USER_ID", ""),
            api_version=values.get("INSTAGRAM_API_VERSION", ""),
            app_secret=values.get("INSTAGRAM_APP_SECRET") or None,
        )
        config.validate()
        return config
