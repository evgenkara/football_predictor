"""Instagram CP-004 adapter; constructed explicitly and never auto-registered."""

import math
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

from content_engine.delivery.adapters import validate_adapter_package
from content_engine.delivery.errors import (
    AdapterCapabilityError, AdapterConfigurationError, AdapterError,
    AdapterPermanentError, AdapterTransientError, AdapterUncertainError,
)
from content_engine.delivery.models import AdapterCapabilities, AdapterDeliveryResult
from content_engine.delivery.staging import (
    MediaStaging, PinnedMedia, TransportMedia, create_jpeg_derivative,
)
from content_engine.delivery.worker import DELIVERY_LEASE_DURATION
from content_engine.models import PublicationJob
from content_engine.services.publications import PublicationPackage

from .client import InstagramClient
from .errors import InstagramFailure, map_failure
from .readiness import PollingPolicy, wait_until_ready


class LocalArtifactReader:
    """Read only below an explicitly supplied artifact root and verify CP-001 hash."""

    def __init__(self, root: Path):
        self._root = Path(root).resolve()

    def __call__(self, pin: PinnedMedia) -> bytes:
        content = None
        try:
            path = (self._root / pin.artifact_path).resolve()
            if path.is_relative_to(self._root):
                content = path.read_bytes()
        except OSError:
            pass
        if content is None:
            raise AdapterPermanentError("Pinned artifact is unavailable within its governed root.")
        pin.verify(content)
        return content


class InstagramPlatformAdapter:
    destination = PublicationJob.Destination.INSTAGRAM

    def __init__(self, *, client: InstagramClient, staging: MediaStaging,
                 resolver: Callable[[PublicationPackage], tuple[PinnedMedia, ...]],
                 reader: Callable[[PinnedMedia], bytes], clock: Callable[[], datetime],
                 monotonic: Callable[[], float], sleeper: Callable[[float], None],
                 staging_ttl: timedelta, polling: PollingPolicy = PollingPolicy(),
                 delivery_timeout_seconds: float = 600):
        if (isinstance(delivery_timeout_seconds, bool)
                or not isinstance(delivery_timeout_seconds, (int, float))
                or not math.isfinite(delivery_timeout_seconds)
                or not 0 < delivery_timeout_seconds < DELIVERY_LEASE_DURATION.total_seconds()):
            raise AdapterConfigurationError("Instagram delivery budget must fit inside the worker lease.")
        if staging_ttl <= timedelta(seconds=delivery_timeout_seconds):
            raise AdapterConfigurationError("Staging TTL must exceed the complete delivery budget.")
        self._client = client
        self._staging = staging
        self._resolver = resolver
        self._reader = reader
        self._clock = clock
        self._monotonic = monotonic
        self._sleeper = sleeper
        self._ttl = staging_ttl
        self._polling = polling
        self._delivery_timeout = delivery_timeout_seconds
        self._capabilities = AdapterCapabilities(
            destination=self.destination,
            supported_placements=frozenset({PublicationJob.Placement.FEED,
                                            PublicationJob.Placement.REEL,
                                            PublicationJob.Placement.CAROUSEL}),
            supported_media_kinds=frozenset(PublicationJob.MediaKind.values),
        )

    def capabilities(self):
        return self._capabilities

    def _check_deadline(self, deadline):
        if self._monotonic() >= deadline:
            raise AdapterTransientError("Instagram delivery budget exhausted before publishing.")

    def _revoke(self, staged):
        complete = True
        for item in staged:
            try:
                self._staging.revoke(item.identity)
            except Exception:
                # Never log raw staging errors or lose an already confirmed post.
                complete = False
        return complete

    def publish(self, package: PublicationPackage) -> AdapterDeliveryResult:
        validate_adapter_package(self._capabilities, package)
        placement = {
            PublicationJob.MediaKind.SINGLE_IMAGE: PublicationJob.Placement.FEED,
            PublicationJob.MediaKind.VIDEO: PublicationJob.Placement.REEL,
            PublicationJob.MediaKind.CAROUSEL: PublicationJob.Placement.CAROUSEL,
        }
        if package.placement != placement[package.media_kind]:
            raise AdapterCapabilityError("Instagram placement does not match its media kind.")
        deadline = self._monotonic() + self._delivery_timeout
        staged = []
        publishing = False
        container = None
        error = None
        try:
            pins = tuple(self._resolver(package))
            carousel = package.media_kind == PublicationJob.MediaKind.CAROUSEL
            if (tuple(pin.artifact_path for pin in pins) != package.artifact_paths
                    or not (2 <= len(pins) <= 10 if carousel else len(pins) == 1)):
                raise AdapterCapabilityError("Resolved media must match the exact ordered CP-001 paths.")
            media = []
            for pin in pins:
                allowed = ("video/mp4",) if package.media_kind == PublicationJob.MediaKind.VIDEO else (
                    "image/png", "image/jpeg"
                )
                if pin.media_type not in allowed:
                    raise AdapterCapabilityError("Pinned media type does not match the publication.")
                master = self._reader(pin)
                pin.verify(master)
                media.append(create_jpeg_derivative(pin, master) if pin.media_type == "image/png"
                             else TransportMedia(pin, master, pin.media_type))
            # Read and verify every master before staging/creating any container.
            children = []
            for item in media:
                self._check_deadline(deadline)
                lease = self._staging.stage(item, now=self._clock(), ttl=self._ttl)
                staged.append(lease)
                if (lease.source != item.source or lease.transport_identity != item.identity
                        or lease.transport_sha256 != item.sha256 or lease.media_type != item.media_type
                        or lease.expires_at - self._clock() < timedelta(seconds=self._delivery_timeout)):
                    raise AdapterConfigurationError("Staging did not preserve the transport contract or TTL.")
                self._check_deadline(deadline)
                caption = "" if carousel else package.caption
                if item.media_type == "video/mp4":
                    container = self._client.create_video_container(
                        video_url=lease.url, caption=caption, is_carousel_item=carousel
                    )
                else:
                    container = self._client.create_image_container(
                        image_url=lease.url, caption=caption, is_carousel_item=carousel
                    )
                wait_until_ready(self._client, container, policy=self._polling,
                                 monotonic=self._monotonic, sleeper=self._sleeper, deadline=deadline)
                children.append(container)
            if carousel:
                self._check_deadline(deadline)
                container = self._client.create_carousel_container(children=tuple(children), caption=package.caption)
                wait_until_ready(self._client, container, policy=self._polling,
                                 monotonic=self._monotonic, sleeper=self._sleeper, deadline=deadline)
            self._check_deadline(deadline)
            publishing = True
            published = self._client.publish_container(container)
        except AdapterError as caught:
            failure = getattr(caught, "failure", None)
            if isinstance(failure, InstagramFailure):
                error = map_failure(failure)
            elif publishing:
                error = map_failure(InstagramFailure(ambiguous_publish=True, container_id=container.id))
            else:
                # Injected readers/stagers can raise typed errors with unsafe
                # text or chained HTTP exceptions. Preserve taxonomy, not text.
                for kind in (AdapterUncertainError, AdapterTransientError, AdapterCapabilityError,
                             AdapterConfigurationError, AdapterPermanentError, AdapterError):
                    if isinstance(caught, kind):
                        error = kind("Instagram delivery preparation or readiness failed.")
                        break
        except Exception:
            # Unknown dependency errors must not bring signed URLs or traceback
            # context into CP-005 persistence. After publish invocation be uncertain.
            error = map_failure(InstagramFailure(ambiguous_publish=publishing,
                                                container_id=container.id if container else None))
        if error is not None:
            if not isinstance(error, (AdapterTransientError, AdapterUncertainError)):
                self._revoke(staged)
            raise error
        cleaned = self._revoke(staged)
        return AdapterDeliveryResult(
            destination=self.destination, success=True,
            external_publication_id=published.id, provider_status="published",
            metadata={"staging_cleanup": "complete" if cleaned else "deferred"},
        )
