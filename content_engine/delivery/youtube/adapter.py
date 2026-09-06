"""Exact governed MP4 delivery through an explicitly injected two-phase client."""

import math
import time
from typing import Callable

from content_engine.delivery.adapters import validate_adapter_package
from content_engine.delivery.artifacts import LocalArtifactReader
from content_engine.delivery.errors import (
    AdapterCapabilityError, AdapterConfigurationError, AdapterError,
    AdapterPermanentError, AdapterTransientError,
)
from content_engine.delivery.models import AdapterCapabilities, AdapterDeliveryResult
from content_engine.delivery.pinned_media import resolve_pinned_media
from content_engine.delivery.staging import PinnedMedia
from content_engine.delivery.worker import DELIVERY_LEASE_DURATION
from content_engine.models import PublicationJob
from content_engine.services.publications import PublicationPackage

from .client import YouTubeClient, YouTubeRequest, YouTubeVideo
from .errors import Phase, YouTubeFailure, map_failure


class YouTubePlatformAdapter:
    destination = PublicationJob.Destination.YOUTUBE

    def __init__(self, *, client: YouTubeClient, reader: LocalArtifactReader,
                 delivery_timeout_seconds: float,
                 monotonic: Callable[[], float] = time.monotonic,
                 resolver: Callable[[PublicationPackage], tuple[PinnedMedia, ...]] = resolve_pinned_media):
        if (isinstance(delivery_timeout_seconds, bool)
                or not isinstance(delivery_timeout_seconds, (int, float))
                or not math.isfinite(delivery_timeout_seconds)
                or not 0 < delivery_timeout_seconds < DELIVERY_LEASE_DURATION.total_seconds()):
            raise AdapterConfigurationError("YouTube delivery budget must fit inside the worker lease.")
        self._client = client
        self._reader = reader
        self._resolver = resolver
        self._monotonic = monotonic
        self._delivery_timeout = delivery_timeout_seconds
        self._capabilities = AdapterCapabilities(
            destination=self.destination,
            supported_placements=frozenset({PublicationJob.Placement.SHORT}),
            supported_media_kinds=frozenset({PublicationJob.MediaKind.VIDEO}),
        )

    def capabilities(self) -> AdapterCapabilities:
        return self._capabilities

    def _check_deadline(self, deadline):
        if self._monotonic() >= deadline:
            raise AdapterTransientError("YouTube delivery budget exhausted before byte submission.")

    def publish(self, package: PublicationPackage) -> AdapterDeliveryResult:
        validate_adapter_package(self._capabilities, package)
        uploading = False
        error = None
        try:
            deadline = self._monotonic() + self._delivery_timeout
            self._check_deadline(deadline)
            pins = tuple(self._resolver(package))
            if (len(pins) != 1 or not isinstance(pins[0], PinnedMedia)
                    or (pins[0].artifact_path,) != package.artifact_paths):
                raise AdapterCapabilityError("Resolved media must match the exact single CP-001 path.")
            pin = pins[0]
            if pin.media_type != "video/mp4":
                raise AdapterCapabilityError("YouTube requires a pinned MP4 video.")
            content = self._reader(pin)
            pin.verify(content)
            # The typed request owns validation; invalid governed metadata is configuration.
            try:
                request = YouTubeRequest(title=package.title, description=package.caption,
                                         privacy_status=package.visibility,
                                         video_bytes=content, mime_type=pin.media_type)
            except AdapterPermanentError:
                request = None
            if request is None:
                raise AdapterConfigurationError("Invalid governed YouTube upload metadata or bytes.")
            self._check_deadline(deadline)
            prepared = self._client.start_upload(request)
            self._check_deadline(deadline)
            # Abandonment here is safe: start_upload cannot submit MP4 bytes.
            self._check_deadline(deadline)
            uploading = True
            video = self._client.finish_upload(prepared)
            if not isinstance(video, YouTubeVideo):
                raise ValueError("Invalid YouTube upload result.")
            video.__post_init__()
        except AdapterError as caught:
            failure = getattr(caught, "failure", None)
            if isinstance(failure, YouTubeFailure):
                error = map_failure(failure)
            elif uploading:
                error = map_failure(YouTubeFailure(Phase.UPLOAD, ambiguous=True))
            else:
                for kind in (AdapterTransientError, AdapterCapabilityError,
                             AdapterConfigurationError, AdapterPermanentError):
                    if isinstance(caught, kind):
                        error = kind("YouTube delivery preparation failed.")
                        break
                else:
                    error = AdapterConfigurationError("YouTube delivery preparation failed.")
        except OSError:
            error = map_failure(YouTubeFailure(
                Phase.UPLOAD if uploading else Phase.SESSION,
                network=True, ambiguous=uploading))
        except Exception:
            error = map_failure(YouTubeFailure(
                Phase.UPLOAD if uploading else Phase.SESSION,
                configuration=not uploading, ambiguous=uploading))
        if error is not None:
            # Raise outside handlers so raw dependency messages/chains are not retained.
            raise error
        return AdapterDeliveryResult(
            destination=self.destination, success=True,
            external_publication_id=video.video_id, provider_status="uploaded",
        )
