"""Explicit CP-005 production composition; importing this module performs no IO."""

import math
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from time import monotonic, sleep
from typing import Mapping

from django.conf import settings

from content_engine.delivery.errors import AdapterConfigurationError
from content_engine.delivery.artifacts import LocalArtifactReader
from content_engine.delivery.facebook.adapter import FacebookPlatformAdapter
from content_engine.delivery.facebook.client import create_live_facebook_client
from content_engine.delivery.facebook.config import FacebookConfig
from content_engine.delivery.instagram.adapter import InstagramPlatformAdapter
from content_engine.delivery.instagram.client import create_live_instagram_client
from content_engine.delivery.instagram.config import InstagramConfig
from content_engine.delivery.instagram.readiness import PollingPolicy
from content_engine.delivery.pinned_media import resolve_pinned_media
from content_engine.delivery.r2_staging import R2Config, R2MediaStaging
from content_engine.delivery.registry import PlatformAdapterRegistry
from content_engine.delivery.worker import DELIVERY_LEASE_DURATION
from content_engine.delivery.youtube.adapter import YouTubePlatformAdapter
from content_engine.delivery.youtube.client import create_live_youtube_client
from content_engine.delivery.youtube.config import YouTubeConfig
from content_engine.delivery.youtube.oauth import create_live_youtube_token_provider


def _number(values, name, default, *, integer=False):
    value = None
    try:
        value = (int if integer else float)(values.get(name, str(default)))
        if not math.isfinite(value):
            value = None
    except (TypeError, ValueError, OverflowError):
        value = None
    if value is None or value <= 0:
        # Raise outside the handler so invalid values cannot leak via context.
        raise AdapterConfigurationError(f"{name} must be finite and positive.")
    return value


def _enabled(values, name):
    flag = values.get(name, "").strip().lower()
    if flag in ("", "false", "0", "no", "off"):
        return False
    if flag not in ("true", "1", "yes", "on"):
        raise AdapterConfigurationError(f"{name} must be an explicit boolean.")
    return True


def build_publication_delivery_registry(
    environ: Mapping[str, str] | None = None,
) -> PlatformAdapterRegistry:
    """Build explicitly enabled adapters without artifact or network IO.

    Each destination independently defaults OFF. Only true/1/yes/on enable
    it; missing/empty/false/0/no/off disable it. Invalid flags fail closed.
    Build once per worker process and pass this registry to CP-005.
    """
    values = os.environ if environ is None else environ
    registry = PlatformAdapterRegistry()
    instagram_enabled = _enabled(values, "INSTAGRAM_DELIVERY_ENABLED")
    facebook_enabled = _enabled(values, "FACEBOOK_DELIVERY_ENABLED")
    youtube_enabled = _enabled(values, "YOUTUBE_DELIVERY_ENABLED")
    if instagram_enabled:
        registry.register(_build_instagram(values))
    if facebook_enabled:
        registry.register(_build_facebook(values))
    if youtube_enabled:
        registry.register(_build_youtube(values))
    return registry


def _build_youtube(values):
    config = YouTubeConfig.from_environment(values)
    config.validate()
    oauth_timeout = _number(values, "YOUTUBE_OAUTH_HTTP_TIMEOUT_SECONDS", 30)
    http_timeout = _number(values, "YOUTUBE_HTTP_TIMEOUT_SECONDS", 120)
    delivery_timeout = _number(values, "YOUTUBE_DELIVERY_TIMEOUT_SECONDS", 600)
    # Reserve an HTTP budget for a PUT started immediately before the deadline.
    if not delivery_timeout + http_timeout < DELIVERY_LEASE_DURATION.total_seconds():
        raise AdapterConfigurationError("YouTube delivery and HTTP budgets must fit inside the worker lease.")
    root = Path(settings.BASE_DIR)
    if not root.is_absolute():
        raise AdapterConfigurationError("Content artifact BASE_DIR must be absolute.")
    provider = create_live_youtube_token_provider(config, timeout_seconds=oauth_timeout)
    client = create_live_youtube_client(
        config=config, token_provider=provider, timeout_seconds=http_timeout,
    )
    return YouTubePlatformAdapter(
        client=client, reader=LocalArtifactReader(root), resolver=resolve_pinned_media,
        monotonic=monotonic, delivery_timeout_seconds=delivery_timeout,
    )


def _build_instagram(values):
    instagram = InstagramConfig.from_environment(values)
    r2 = R2Config.from_environment(values)
    r2.validate()
    http_timeout = _number(values, "INSTAGRAM_HTTP_TIMEOUT_SECONDS", 30)
    delivery_timeout = _number(values, "INSTAGRAM_DELIVERY_TIMEOUT_SECONDS", 600)
    ttl_seconds = _number(values, "INSTAGRAM_STAGING_TTL_SECONDS", 1800, integer=True)
    polling = PollingPolicy(
        interval_seconds=_number(values, "INSTAGRAM_POLLING_INTERVAL_SECONDS", 1),
        max_attempts=_number(values, "INSTAGRAM_POLLING_MAX_ATTEMPTS", 5, integer=True),
        timeout_seconds=_number(values, "INSTAGRAM_POLLING_TIMEOUT_SECONDS", 60),
    )
    if not http_timeout <= delivery_timeout < DELIVERY_LEASE_DURATION.total_seconds():
        raise AdapterConfigurationError("Instagram HTTP and delivery budgets must fit the worker lease.")
    if not delivery_timeout < ttl_seconds <= R2MediaStaging.MAX_TTL.total_seconds():
        raise AdapterConfigurationError("Staging TTL must exceed delivery budget and fit R2 limits.")

    # Renderers and CP-001 pins use BASE_DIR-relative artifacts/content/... paths.
    # CONTENT_ASSET_ROOT is for input assets (e.g. crests), not rendered artifacts.
    root = Path(settings.BASE_DIR)
    if not root.is_absolute():
        raise AdapterConfigurationError("Content artifact BASE_DIR must be absolute.")
    reader = LocalArtifactReader(root)
    client = create_live_instagram_client(instagram, timeout_seconds=http_timeout)
    staging = R2MediaStaging(r2)
    return InstagramPlatformAdapter(
        client=client, staging=staging, resolver=resolve_pinned_media, reader=reader,
        clock=lambda: datetime.now(timezone.utc), monotonic=monotonic, sleeper=sleep,
        staging_ttl=timedelta(seconds=ttl_seconds), polling=polling,
        delivery_timeout_seconds=delivery_timeout,
    )


def _build_facebook(values):
    facebook = FacebookConfig.from_environment(values)
    r2 = R2Config.from_environment(values)
    r2.validate()
    http_timeout = _number(values, "FACEBOOK_HTTP_TIMEOUT_SECONDS", 30)
    delivery_timeout = _number(values, "FACEBOOK_DELIVERY_TIMEOUT_SECONDS", 600)
    ttl_seconds = _number(values, "FACEBOOK_STAGING_TTL_SECONDS", 1800, integer=True)
    if not http_timeout <= delivery_timeout < DELIVERY_LEASE_DURATION.total_seconds():
        raise AdapterConfigurationError("Facebook HTTP and delivery budgets must fit the worker lease.")
    if not delivery_timeout < ttl_seconds <= R2MediaStaging.MAX_TTL.total_seconds():
        raise AdapterConfigurationError("Staging TTL must exceed delivery budget and fit R2 limits.")
    root = Path(settings.BASE_DIR)
    if not root.is_absolute():
        raise AdapterConfigurationError("Content artifact BASE_DIR must be absolute.")
    return FacebookPlatformAdapter(
        client=create_live_facebook_client(facebook, timeout_seconds=http_timeout),
        staging=R2MediaStaging(r2), reader=LocalArtifactReader(root),
        resolver=resolve_pinned_media, clock=lambda: datetime.now(timezone.utc),
        monotonic=monotonic, staging_ttl=timedelta(seconds=ttl_seconds),
        delivery_timeout_seconds=delivery_timeout,
    )
