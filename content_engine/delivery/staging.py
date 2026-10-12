"""Pinned media, governed derivatives and temporary delivery-only staging.

The in-memory implementation simulates availability; its .invalid URLs are never
publicly served. Production staging must implement the same expiry/revoke rules.
"""

import hashlib
import ipaddress
import json
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import PurePosixPath
from typing import Protocol
from urllib.parse import urlsplit

from content_engine.delivery.errors import (
    AdapterCapabilityError,
    AdapterConfigurationError,
    AdapterPermanentError,
)


def _digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _sha256(value):
    if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None:
        raise AdapterPermanentError("Media requires a lowercase SHA-256 digest.")


def _aware(value):
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise AdapterConfigurationError("Staging timestamps must be timezone-aware.")


def validate_https_url(url: str) -> None:
    valid = False
    try:
        parts = urlsplit(url)
        host = parts.hostname
        valid = (parts.scheme == "https" and bool(host) and parts.username is None
                 and parts.password is None and not parts.fragment
                 and not any(character.isspace() or ord(character) < 32 for character in url)
                 and "\\" not in url and parts.port in (None, 443)
                 and host != "localhost" and not host.endswith(".localhost"))
        if valid:
            try:
                valid = ipaddress.ip_address(host).is_global
            except ValueError:
                valid = "." in host and re.fullmatch(r"[a-zA-Z0-9.-]+", host) is not None
    except (ValueError, TypeError, AttributeError):
        pass
    if not valid:
        raise AdapterConfigurationError("Media staging requires a public HTTPS URL.")


@dataclass(frozen=True)
class PinnedMedia:
    artifact_fingerprint: str
    artifact_path: str
    sha256: str
    media_type: str

    def __post_init__(self):
        _sha256(self.artifact_fingerprint)
        _sha256(self.sha256)
        path = PurePosixPath(self.artifact_path)
        if (path.is_absolute() or ".." in path.parts or "\\" in self.artifact_path
                or str(path) != self.artifact_path or path.parts[:2] != ("artifacts", "content")):
            raise AdapterPermanentError("Pinned media requires a governed relative artifact path.")
        if self.media_type not in ("image/png", "image/jpeg", "video/mp4"):
            raise AdapterCapabilityError("Unsupported pinned media type.")

    @property
    def identity(self) -> str:
        return _digest(asdict(self))

    def verify(self, content: bytes) -> None:
        if hashlib.sha256(content).hexdigest() != self.sha256:
            raise AdapterPermanentError("Pinned media bytes do not match CP-001 source hash.")


@dataclass(frozen=True)
class JpegConversionSpec:
    """V1 transport policy. New settings require an explicit governed revision."""

    revision: str = field(default="instagram-jpeg-v1", init=False)
    quality: int = field(default=90, init=False)
    subsampling: int = field(default=0, init=False)
    optimize: bool = field(default=False, init=False)
    progressive: bool = field(default=False, init=False)
    color_mode: str = field(default="RGB", init=False)
    alpha_background: str = field(default="#ffffff", init=False)
    metadata: str = field(default="strip", init=False)
    resizing: str = field(default="none", init=False)


@dataclass(frozen=True)
class TransportMedia:
    source: PinnedMedia
    content: bytes = field(repr=False)
    media_type: str
    conversion: JpegConversionSpec | None = None
    encoder: str | None = None

    def __post_init__(self):
        if not isinstance(self.content, bytes):
            raise AdapterPermanentError("Transport media bytes must be immutable.")
        if self.conversion is None:
            self.source.verify(self.content)
            if self.media_type != self.source.media_type or self.encoder is not None:
                raise AdapterCapabilityError("Unconverted transport must match its source.")
        elif (not isinstance(self.conversion, JpegConversionSpec)
              or self.source.media_type != "image/png" or self.media_type != "image/jpeg"
              or not self.encoder):
            raise AdapterCapabilityError("Only governed PNG to JPEG derivatives are supported.")

    @property
    def sha256(self):
        return hashlib.sha256(self.content).hexdigest()

    @property
    def identity(self):
        return _digest({"source": self.source.identity, "sha256": self.sha256,
                        "media_type": self.media_type, "encoder": self.encoder,
                        "conversion": asdict(self.conversion) if self.conversion else None})


def create_jpeg_derivative(source: PinnedMedia, master_bytes: bytes) -> TransportMedia:
    """Convert in memory using existing Pillow; never write or replace the master.

    Determinism is scoped to the recorded Pillow/libjpeg versions. This does not
    certify platform dimensions/aspect ratios; the future adapter owns those.
    """
    from PIL import Image, __version__, features

    source.verify(master_bytes)
    if source.media_type != "image/png":
        raise AdapterCapabilityError("JPEG derivative requires a pinned PNG master.")
    spec = JpegConversionSpec()
    result = None
    try:
        with Image.open(BytesIO(master_bytes)) as master:
            if master.format == "PNG" and not getattr(master, "is_animated", False):
                rgba = master.convert("RGBA")
                canvas = Image.new(spec.color_mode, master.size, spec.alpha_background)
                canvas.paste(rgba, mask=rgba.getchannel("A"))
                output = BytesIO()
                canvas.save(output, format="JPEG", quality=spec.quality,
                            subsampling=spec.subsampling, optimize=spec.optimize,
                            progressive=spec.progressive)
                result = output.getvalue()
    except (OSError, ValueError, Image.DecompressionBombError):
        pass
    if result is None:
        raise AdapterPermanentError("Cannot create JPEG derivative from pinned PNG.")
    return TransportMedia(source, result, "image/jpeg", spec,
                          f"Pillow/{__version__};libjpeg/{features.version_codec('jpg')}")


@dataclass(frozen=True)
class StagedMedia:
    identity: str
    source: PinnedMedia
    transport_identity: str
    transport_sha256: str
    media_type: str
    url: str = field(repr=False)
    staged_at: datetime
    expires_at: datetime

    def __post_init__(self):
        validate_https_url(self.url)
        _aware(self.staged_at)
        _aware(self.expires_at)
        if self.expires_at <= self.staged_at:
            raise AdapterConfigurationError("Staged media TTL must be positive.")

    def expired(self, *, now: datetime):
        _aware(now)
        return now >= self.expires_at


class MediaStaging(Protocol):
    def stage(self, media: TransportMedia, *, now: datetime, ttl: timedelta) -> StagedMedia:
        """Expose exact transport bytes temporarily over public HTTPS."""

    def revoke(self, identity: str) -> None:
        """Idempotently make this staged lease unavailable."""

    def cleanup(self, *, now: datetime) -> int:
        """Revoke expired leases and delete their staged bytes; return count."""


class InMemoryMediaStaging:
    def __init__(self):
        self._objects: dict[str, tuple[StagedMedia, bytes]] = {}
        self._revoked: set[str] = set()

    def stage(self, media: TransportMedia, *, now: datetime, ttl: timedelta) -> StagedMedia:
        _aware(now)
        if ttl <= timedelta(0):
            raise AdapterConfigurationError("Staged media TTL must be positive.")
        expires_at = now + ttl
        # Content identity is stable; the lease identity also includes its exact
        # validity window, so revoking an old lease cannot revoke a later one.
        identity = _digest({"transport": media.identity,
                            "start": now.astimezone(timezone.utc).isoformat(),
                            "expiry": expires_at.astimezone(timezone.utc).isoformat()})
        if identity in self._revoked:
            raise AdapterPermanentError("A revoked staging lease cannot be reopened.")
        staged = StagedMedia(identity, media.source, media.identity, media.sha256,
                             media.media_type, f"https://media-staging.invalid/{identity}",
                             now, expires_at)
        self._objects[identity] = (staged, media.content)
        return staged

    def read(self, identity: str, *, now: datetime) -> bytes:
        _aware(now)
        entry = self._objects.get(identity)
        if entry is None or entry[0].expired(now=now) or now < entry[0].staged_at:
            raise AdapterPermanentError("Staged media lease is unavailable.")
        return entry[1]

    def revoke(self, identity: str) -> None:
        self._objects.pop(identity, None)
        self._revoked.add(identity)

    def cleanup(self, *, now: datetime) -> int:
        _aware(now)
        expired = [key for key, (staged, _) in self._objects.items() if staged.expired(now=now)]
        for identity in expired:
            self.revoke(identity)
        return len(expired)


def stage_ordered_media(staging: MediaStaging, media: tuple[TransportMedia, ...],
                        *, now: datetime, ttl: timedelta) -> tuple[StagedMedia, ...]:
    """Preserve CP-001 order exactly; never discover or sort filenames."""
    return tuple(staging.stage(item, now=now, ttl=ttl) for item in media)
