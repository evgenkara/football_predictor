"""Explicit, lazily loaded TikTok credentials, independent of private R2 staging."""

import ipaddress
import os
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from content_engine.delivery.errors import AdapterConfigurationError
from content_engine.delivery.staging import validate_https_url


def _origin(value):
    validate_https_url(value)
    parts = urlsplit(value)
    host = parts.hostname
    valid = parts.path in ("", "/") and "?" not in value and "#" not in value
    try:
        ipaddress.ip_address(host)
    except ValueError:
        labels = host.split(".")
        valid = (valid and len(host) <= 253 and not labels[-1].isdigit()
                 and not host.endswith((".local", ".internal", ".localhost"))
                 and all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                         for label in labels))
    if not valid:
        raise AdapterConfigurationError("TikTok staging requires a public HTTPS origin.")
    return value.rstrip("/")


@dataclass(frozen=True, repr=False)
class TikTokR2Config:
    access_key_id: str
    secret_access_key: str
    endpoint: str
    bucket_name: str
    media_base_url: str

    def __repr__(self):
        return "TikTokR2Config(<redacted>)"

    def __post_init__(self):
        for value in (self.access_key_id, self.secret_access_key):
            if (not isinstance(value, str) or not value.strip() or value != value.strip()
                    or any(ord(char) < 32 or ord(char) == 127 for char in value)):
                raise AdapterConfigurationError("TikTok R2 credentials must be nonempty and header-safe.")
        object.__setattr__(self, "endpoint", _origin(self.endpoint))
        object.__setattr__(self, "media_base_url", _origin(self.media_base_url))
        # Explicit DNS-compatible R2 bucket; exclude dotted names and S3 aliases.
        if (not isinstance(self.bucket_name, str)
                or re.fullmatch(r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]", self.bucket_name) is None
                or self.bucket_name.startswith(("xn--", "sthree-", "amzn-s3-demo-"))
                or self.bucket_name.endswith(("-s3alias", "--ol-s3", "--x-s3", "--table-s3"))):
            raise AdapterConfigurationError("TikTok R2 requires an explicit valid bucket name.")

    @classmethod
    def from_environment(cls, environ=None):
        values = os.environ if environ is None else environ
        return cls(*(values.get(name, "") for name in (
            "TIKTOK_R2_ACCESS_KEY_ID", "TIKTOK_R2_SECRET_ACCESS_KEY", "TIKTOK_R2_ENDPOINT",
            "TIKTOK_R2_BUCKET_NAME", "TIKTOK_MEDIA_BASE_URL",
        )))
