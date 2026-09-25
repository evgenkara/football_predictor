"""Explicit, lazy Page Access Token configuration (no token acquisition)."""

import os
import re
from dataclasses import dataclass
from typing import Mapping

from content_engine.delivery.errors import AdapterConfigurationError


@dataclass(frozen=True, repr=False)
class FacebookConfig:
    page_access_token: str
    page_id: str
    api_version: str

    def __post_init__(self):
        self.validate()

    def __repr__(self):
        return "FacebookConfig(<redacted>)"

    def validate(self):
        # Reject header injection before a connection can be created.
        if (not isinstance(self.page_access_token, str) or not self.page_access_token
                or any(not 33 <= ord(char) <= 126 for char in self.page_access_token)):
            raise AdapterConfigurationError("FACEBOOK_PAGE_ACCESS_TOKEN is required and must be header-safe.")
        if not isinstance(self.page_id, str) or not re.fullmatch(r"[0-9]{1,64}", self.page_id):
            raise AdapterConfigurationError("FACEBOOK_PAGE_ID must be numeric (1–64 digits).")
        if not isinstance(self.api_version, str) or not re.fullmatch(r"v[0-9]{2}\.[0-9]", self.api_version):
            raise AdapterConfigurationError("FACEBOOK_API_VERSION must be explicit vXX.X.")

    @classmethod
    def from_environment(cls, environ: Mapping[str, str] | None = None):
        values = os.environ if environ is None else environ
        return cls(values.get("FACEBOOK_PAGE_ACCESS_TOKEN", ""),
                   values.get("FACEBOOK_PAGE_ID", ""), values.get("FACEBOOK_API_VERSION", ""))
