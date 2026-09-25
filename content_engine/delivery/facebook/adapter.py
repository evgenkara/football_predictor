"""Explicitly constructed Facebook SINGLE_IMAGE adapter; no runtime registration."""

import math
from datetime import datetime, timedelta
from typing import Callable

from content_engine.delivery.adapters import validate_adapter_package
from content_engine.delivery.errors import (
    AdapterCapabilityError, AdapterConfigurationError, AdapterError,
    AdapterPermanentError, AdapterTransientError, AdapterUncertainError,
)
from content_engine.delivery.models import AdapterCapabilities, AdapterDeliveryResult
from content_engine.delivery.pinned_media import resolve_pinned_media
from content_engine.delivery.staging import (
    MediaStaging, PinnedMedia, TransportMedia, create_jpeg_derivative, validate_https_url,
)
from content_engine.delivery.worker import DELIVERY_LEASE_DURATION
from content_engine.models import PublicationJob
from content_engine.services.publications import PublicationPackage

from .client import FacebookClient, FacebookPost
from .errors import FacebookFailure, Operation, map_failure


class FacebookPlatformAdapter:
    destination = PublicationJob.Destination.FACEBOOK

    def __init__(self, *, client: FacebookClient, staging: MediaStaging,
                 reader: Callable[[PinnedMedia], bytes], clock: Callable[[], datetime],
                 monotonic: Callable[[], float], staging_ttl: timedelta,
                 delivery_timeout_seconds: float,
                 resolver: Callable[[PublicationPackage], tuple[PinnedMedia, ...]] = resolve_pinned_media):
        if (isinstance(delivery_timeout_seconds, bool)
                or not isinstance(delivery_timeout_seconds, (int, float))
                or not math.isfinite(delivery_timeout_seconds)
                or not 0 < delivery_timeout_seconds < DELIVERY_LEASE_DURATION.total_seconds()):
            raise AdapterConfigurationError("Facebook delivery budget must fit inside the worker lease.")
        if (not isinstance(staging_ttl, timedelta)
                or staging_ttl <= timedelta(seconds=delivery_timeout_seconds)):
            raise AdapterConfigurationError("Staging TTL must exceed the complete delivery budget.")
        self._client = client
        self._staging = staging
        self._reader = reader
        self._resolver = resolver
        self._clock = clock
        self._monotonic = monotonic
        self._ttl = staging_ttl
        self._delivery_timeout = delivery_timeout_seconds
        self._capabilities = AdapterCapabilities(
            destination=self.destination,
            supported_placements=frozenset({PublicationJob.Placement.FEED}),
            supported_media_kinds=frozenset({PublicationJob.MediaKind.SINGLE_IMAGE}),
        )

    def capabilities(self) -> AdapterCapabilities:
        return self._capabilities

    def _check_deadline(self, deadline):
        if self._monotonic() >= deadline:
            raise AdapterTransientError("Facebook delivery budget exhausted before publishing.")

    def _revoke(self, staged):
        if staged is not None:
            try:
                self._staging.revoke(staged.identity)
            except Exception:
                return False
        return True

    def publish(self, package: PublicationPackage) -> AdapterDeliveryResult:
        validate_adapter_package(self._capabilities, package)
        staged = None
        publishing = False
        error = None
        try:
            deadline = self._monotonic() + self._delivery_timeout
            pins = tuple(self._resolver(package))
            if (len(pins) != 1
                    or tuple(pin.artifact_path for pin in pins) != package.artifact_paths):
                raise AdapterCapabilityError("Resolved media must match the exact single CP-001 path.")
            pin = pins[0]
            if pin.media_type not in ("image/png", "image/jpeg"):
                raise AdapterCapabilityError("Facebook feed requires a pinned PNG or JPEG image.")
            master = self._reader(pin)
            pin.verify(master)
            media = (create_jpeg_derivative(pin, master) if pin.media_type == "image/png"
                     else TransportMedia(pin, master, pin.media_type))
            self._check_deadline(deadline)
            staged = self._staging.stage(media, now=self._clock(), ttl=self._ttl)
            if (staged.source != media.source or staged.transport_identity != media.identity
                    or staged.transport_sha256 != media.sha256 or staged.media_type != media.media_type
                    or staged.expires_at - self._clock() <= timedelta(seconds=self._delivery_timeout)):
                raise AdapterConfigurationError("Staging did not preserve the transport contract or TTL.")
            validate_https_url(staged.url)
            self._check_deadline(deadline)
            publishing = True
            published = self._client.publish_image(image_url=staged.url, caption=package.caption)
            # An injected client must also confirm a strict, authoritative photo ID.
            if not isinstance(published, FacebookPost):
                raise ValueError("Invalid Facebook publication result.")
            published.__post_init__()
        except AdapterError as caught:
            failure = getattr(caught, "failure", None)
            if isinstance(failure, FacebookFailure):
                error = map_failure(failure)
            elif publishing:
                error = map_failure(FacebookFailure(operation=Operation.PUBLISH_IMAGE, ambiguous_publish=True))
            else:
                # Preserve dependency taxonomy, never arbitrary messages or chains.
                for kind in (AdapterUncertainError, AdapterTransientError, AdapterCapabilityError,
                             AdapterConfigurationError, AdapterPermanentError, AdapterError):
                    if isinstance(caught, kind):
                        error = kind("Facebook delivery preparation failed.")
                        break
        except Exception:
            error = map_failure(FacebookFailure(operation=Operation.PUBLISH_IMAGE,
                                                ambiguous_publish=publishing))
        if error is not None:
            if not isinstance(error, (AdapterTransientError, AdapterUncertainError)):
                self._revoke(staged)
            # Outside handlers: raw dependency exception context is not retained.
            raise error
        cleaned = self._revoke(staged)
        return AdapterDeliveryResult(
            destination=self.destination, success=True,
            external_publication_id=published.id, provider_status="published",
            metadata={"staging_cleanup": "complete" if cleaned else "deferred"},
        )
