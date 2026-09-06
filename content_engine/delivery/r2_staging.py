"""Private R2 staging with process-local lease bookkeeping; no runtime wiring."""

import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from threading import RLock
from urllib.parse import urlsplit

from content_engine.delivery.errors import (
    AdapterConfigurationError, AdapterPermanentError, AdapterTransientError,
)
from content_engine.delivery.staging import (
    StagedMedia, TransportMedia, _digest, validate_https_url,
)


@dataclass(frozen=True, repr=False)
class R2Config:
    access_key_id: str
    secret_access_key: str
    endpoint: str
    bucket_name: str

    def __repr__(self):
        return "R2Config(<redacted>)"

    @classmethod
    def from_environment(cls, environ=None):
        values = os.environ if environ is None else environ
        return cls(*(values.get(name, "") for name in (
            "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_ENDPOINT", "R2_BUCKET_NAME",
        )))

    def validate(self):
        for name, value in (("R2_ACCESS_KEY_ID", self.access_key_id),
                            ("R2_SECRET_ACCESS_KEY", self.secret_access_key)):
            if not isinstance(value, str) or not value.strip() or value != value.strip():
                raise AdapterConfigurationError(f"{name} is required and must be nonempty.")
        validate_https_url(self.endpoint)
        parts = urlsplit(self.endpoint)
        if parts.path not in ("", "/") or parts.query:
            raise AdapterConfigurationError("R2_ENDPOINT must be an HTTPS origin.")
        if (not isinstance(self.bucket_name, str)
                or re.fullmatch(r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]", self.bucket_name) is None):
            raise AdapterConfigurationError("R2_BUCKET_NAME must be an explicit valid bucket name.")


def _failure(exc, *, deleting=False):
    # Retain only a classification, never the SDK exception or its response.
    if isinstance(exc, ImportError):
        return AdapterConfigurationError("R2 staging SDK dependency is unavailable.")
    from botocore.exceptions import (
        BotoCoreError, ConnectionError, HTTPClientError, NoCredentialsError,
        PartialCredentialsError, ParamValidationError,
    )
    response = getattr(exc, "response", None)
    response = response if isinstance(response, dict) else {}
    metadata = response.get("ResponseMetadata", {})
    error = response.get("Error", {})
    status = metadata.get("HTTPStatusCode") if isinstance(metadata, dict) else None
    code = error.get("Code") if isinstance(error, dict) else None
    if deleting and code in ("NoSuchKey", "NotFound") and status == 404:
        return None
    if (status in (408, 429) or isinstance(status, int) and status >= 500
            or code in ("SlowDown", "Throttling", "ThrottlingException", "RequestTimeout")
            or isinstance(exc, (OSError, ConnectionError, HTTPClientError))):
        return AdapterTransientError("R2 staging temporarily unavailable.")
    if (status in (401, 403) or code in (
        "AccessDenied", "InvalidAccessKeyId", "SignatureDoesNotMatch", "NoSuchBucket",
        "InvalidBucketName", "AuthorizationHeaderMalformed", "ExpiredToken", "InvalidToken",
    ) or isinstance(exc, (NoCredentialsError, PartialCredentialsError, ImportError))):
        return AdapterConfigurationError("R2 staging configuration or access rejected.")
    if isinstance(exc, BotoCoreError) and not isinstance(exc, ParamValidationError):
        return AdapterConfigurationError("R2 staging client configuration failed.")
    return AdapterPermanentError("R2 staging operation rejected.")


def _call(operation, *, deleting=False, **kwargs):
    failure = None
    try:
        return operation(**kwargs)
    except Exception as exc:
        failure = _failure(exc, deleting=deleting)
    # Raise outside the handler: even __context__ cannot retain provider secrets.
    if failure is not None:
        raise failure


def _client(config):
    import boto3
    from botocore.config import Config

    return boto3.client(
        "s3", endpoint_url=config.endpoint, region_name="auto",
        aws_access_key_id=config.access_key_id,
        aws_secret_access_key=config.secret_access_key,
        config=Config(signature_version="s3v4", connect_timeout=5, read_timeout=30,
                      retries={"mode": "standard", "total_max_attempts": 1},
                      s3={"addressing_style": "path"},
                      request_checksum_calculation="when_required",
                      response_checksum_validation="when_required"),
    )


def _timestamp(value):
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise AdapterPermanentError("R2 staging requires timezone-aware timestamps.")


class R2MediaStaging:
    """One instance owns its known leases. Unknown revoke is a safe no-op.

    Keep this instance for the lease lifetime. Restart recovery, cross-process
    revocation and durable tombstones require a future persistent lease index.
    """

    MAX_TTL = timedelta(hours=1)
    PREFIX = "staging/v1"

    def __init__(self, config=None, *, client=None, clock=None):
        config = R2Config.from_environment() if config is None else config
        if not isinstance(config, R2Config):
            raise AdapterConfigurationError("R2 staging requires R2Config.")
        config.validate()
        self._bucket = config.bucket_name
        self._client = _call(_client, config=config) if client is None else client
        self._clock = clock if clock is not None else lambda: datetime.now(timezone.utc)
        self._leases = {}
        self._revoked = set()
        self._lock = RLock()

    def stage(self, media: TransportMedia, *, now: datetime, ttl: timedelta) -> StagedMedia:
        _timestamp(now)
        if not isinstance(media, TransportMedia):
            raise AdapterPermanentError("R2 staging requires TransportMedia.")
        if (not isinstance(ttl, timedelta) or ttl < timedelta(seconds=1)
                or ttl > self.MAX_TTL or ttl.microseconds):
            raise AdapterPermanentError("R2 staging TTL must be whole seconds between 1 and 3600.")
        expires_at = now + ttl
        identity = _digest({"transport": media.identity,
                            "start": now.astimezone(timezone.utc).isoformat(),
                            "expiry": expires_at.astimezone(timezone.utc).isoformat()})
        key = f"{self.PREFIX}/{media.identity}/{identity}"
        with self._lock:
            if identity in self._revoked:
                raise AdapterPermanentError("A revoked staging lease cannot be reopened.")
            self._remaining(now, expires_at)
            # Track even ambiguous PUT/signing failures for bounded cleanup.
            self._leases[identity] = (key, expires_at)
            _call(self._client.put_object, Bucket=self._bucket, Key=key,
                  Body=media.content, ContentType=media.media_type, CacheControl="no-store")
            seconds = self._remaining(now, expires_at)
            url = _call(self._client.generate_presigned_url, ClientMethod="get_object",
                        Params={"Bucket": self._bucket, "Key": key},
                        ExpiresIn=seconds, HttpMethod="GET")
            validate_https_url(url)
            return StagedMedia(identity, media.source, media.identity, media.sha256,
                               media.media_type, url, now, expires_at)

    def _remaining(self, start, expiry):
        current = self._clock()
        _timestamp(current)
        seconds = int((expiry - current).total_seconds())
        if current < start or seconds < 1:
            raise AdapterPermanentError("R2 staging lease is not currently valid.")
        return seconds

    def revoke(self, identity: str) -> None:
        if not isinstance(identity, str) or re.fullmatch(r"[0-9a-f]{64}", identity) is None:
            raise AdapterPermanentError("R2 staging requires a lease identity.")
        with self._lock:
            entry = self._leases.get(identity)
            if entry is not None:
                _call(self._client.delete_object, deleting=True, Bucket=self._bucket, Key=entry[0])
                del self._leases[identity]
            self._revoked.add(identity)

    def cleanup(self, *, now: datetime) -> int:
        _timestamp(now)
        with self._lock:
            expired = [identity for identity, (_, expiry) in self._leases.items() if now >= expiry]
            for identity in expired:
                self.revoke(identity)
            return len(expired)
