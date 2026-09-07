"""Exact-byte public R2 staging. Cleanup deadlines do NOT expire public URLs."""

import re
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from threading import RLock

from content_engine.delivery.errors import AdapterConfigurationError, AdapterPermanentError
from content_engine.delivery.r2_staging import _failure
from content_engine.delivery.staging import PinnedMedia, TransportMedia, _aware
from content_engine.delivery.tiktok.config import TikTokR2Config


def _operation_failure(exc, *, deleting):
    response = getattr(exc, "response", None)
    response = response if isinstance(response, dict) else {}
    error = response.get("Error", {})
    metadata = response.get("ResponseMetadata", {})
    code = error.get("Code") if isinstance(error, dict) else None
    status = metadata.get("HTTPStatusCode") if isinstance(metadata, dict) else None
    failure = _failure(exc)
    # Missing bucket/access is configuration failure, never successful cleanup.
    if (deleting and not isinstance(failure, AdapterConfigurationError)
            and (code == "NoSuchKey" or status == 404)):
        return None
    return failure


def _call(operation, *, deleting=False, **kwargs):
    failure = None
    try:
        return operation(**kwargs)
    except Exception as exc:
        failure = _operation_failure(exc, deleting=deleting)
    # Do not retain an SDK exception, its response body, or a secret-bearing chain.
    if failure is not None:
        raise failure


def _stop_hidden_retries(response=None, caught_exception=None, **kwargs):
    """Run before botocore's S3 redirector (which can even issue HeadBucket)."""
    if caught_exception is not None:
        raise caught_exception
    if response is not None and (response[0].status_code >= 300 or response[1].get("Error")):
        from botocore.exceptions import ClientError

        raise ClientError(response[1], "TikTokStaging")


def _client(config):
    import boto3
    from botocore.config import Config

    client = boto3.client(
        "s3", endpoint_url=config.endpoint, region_name="auto",
        aws_access_key_id=config.access_key_id, aws_secret_access_key=config.secret_access_key,
        config=Config(signature_version="s3v4", connect_timeout=5, read_timeout=30,
                      retries={"mode": "standard", "total_max_attempts": 1}, proxies={},
                      s3={"addressing_style": "path"},
                      request_checksum_calculation="when_required",
                      response_checksum_validation="when_required"),
    )
    # total_max_attempts alone does not disable S3 region redirects.
    client.meta.events.register_first("needs-retry.s3", _stop_hidden_retries)
    return client


@dataclass(frozen=True)
class TikTokStagedMedia:
    """Public URL remains available until actual deletion, including after cleanup_after."""

    identity: str
    source: PinnedMedia
    transport_identity: str
    transport_sha256: str
    media_type: str
    object_key: str
    url: str = field(repr=False)
    staged_at: datetime
    cleanup_after: datetime


class TikTokPublicMediaStaging:
    """One instance owns its leases; unknown revoke is a safe no-op.

    Explicit revoke/delete is primary cleanup. Call cleanup periodically even
    after failed PUTs. The process-local index includes ambiguous PUTs and used
    identities, but is lost at restart; bucket lifecycle under tiktok/ is the
    external crash/restart fallback. No cross-process revocation is provided.
    Injected clients must also enforce no redirects, retries or proxy discovery.
    """

    PREFIX = "tiktok/v1"
    MAX_TTL = timedelta(hours=1)

    def __init__(self, config=None, *, client=None, clock=None, identity_factory=None):
        config = TikTokR2Config.from_environment() if config is None else config
        if not isinstance(config, TikTokR2Config):
            raise AdapterConfigurationError("TikTok staging requires TikTokR2Config.")
        self._bucket = config.bucket_name
        self._base_url = config.media_base_url
        self._client = _call(_client, config=config) if client is None else client
        self._clock = clock if clock is not None else lambda: datetime.now(timezone.utc)
        self._identity_factory = (identity_factory if identity_factory is not None
                                  else lambda: secrets.token_hex(32))
        self._leases = {}
        self._used = set()
        self._lock = RLock()

    def stage(self, media: TransportMedia, *, ttl=timedelta(minutes=10)) -> TikTokStagedMedia:
        if (not isinstance(media, TransportMedia) or media.media_type != "video/mp4"
                or not media.content or media.conversion is not None):
            raise AdapterPermanentError("TikTok staging requires nonempty video/mp4 TransportMedia.")
        if (not isinstance(ttl, timedelta) or ttl < timedelta(seconds=1)
                or ttl > self.MAX_TTL or ttl.microseconds):
            raise AdapterPermanentError("TikTok cleanup TTL must be whole seconds between 1 and 3600.")
        now = self._clock()
        _aware(now)
        with self._lock:
            identity = self._identity_factory()
            if not isinstance(identity, str) or re.fullmatch(r"[0-9a-f]{64}", identity) is None:
                raise AdapterConfigurationError("TikTok staging requires a 256-bit hex object identity.")
            if identity in self._used:
                raise AdapterPermanentError("TikTok staging object identity cannot be reused.")
            key = f"{self.PREFIX}/{identity}.mp4"
            result = TikTokStagedMedia(identity, media.source, media.identity, media.sha256,
                                       media.media_type, key, f"{self._base_url}/{key}", now, now + ttl)
            self._used.add(identity)
            # Track before PUT: a timeout can leave an object requiring deletion.
            self._leases[identity] = result
            _call(self._client.put_object, Bucket=self._bucket, Key=key, Body=media.content,
                  ContentType="video/mp4", CacheControl="no-store")
            return result

    def revoke(self, identity: str) -> None:
        if not isinstance(identity, str) or re.fullmatch(r"[0-9a-f]{64}", identity) is None:
            raise AdapterPermanentError("TikTok staging requires a local lease identity.")
        with self._lock:
            result = self._leases.get(identity)
            if result is not None:
                _call(self._client.delete_object, deleting=True,
                      Bucket=self._bucket, Key=result.object_key)
                del self._leases[identity]

    def cleanup(self, *, now=None) -> int:
        now = self._clock() if now is None else now
        _aware(now)
        with self._lock:
            due = [identity for identity, result in self._leases.items() if now >= result.cleanup_after]
            for identity in due:
                self.revoke(identity)
            return len(due)
