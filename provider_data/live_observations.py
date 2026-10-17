"""Append-only, bounded, identity-safe live provider observations.

These snapshots are independent from the mutable RawMatchData materialized view.
A canonical match must already be resolved; this never performs fuzzy matching
or provider HTTP requests. Each fetch remains immutable, even if unchanged.
"""
import hashlib
import json

from django.db import transaction
from django.utils import timezone

from football.models import ExternalMatchId, ExternalProvider

from provider_data.models import (
    ObservationPhase,
    Provider,
    ProviderMatchLink,
    ProviderRawSnapshot,
    ProviderSourceKind,
    SemanticStatus,
)


def record_live_observation(
    *,
    provider_slug,
    provider_name,
    match,
    external_match_id,
    capability,
    endpoint,
    parameters,
    payload,
    collector_version,
    metadata=None,
    phase=ObservationPhase.LIVE,
):
    """Record a changed provider response for an explicitly verified fixture."""
    if (
        not provider_slug
        or not provider_name
        or match is None
        or not getattr(match, "pk", None)
        or not external_match_id
        or not capability
        or not endpoint
        or not collector_version
        or not isinstance(parameters, dict)
        or not isinstance(payload, dict)
    ):
        raise ValueError("Verified identity and complete RAW metadata are required")

    if phase not in (ObservationPhase.LIVE, ObservationPhase.PREMATCH):
        raise ValueError("Unsupported LIVE/PREMATCH observation phase")

    if metadata is not None and (
        not isinstance(metadata, dict)
        or set(metadata) - {"batch_embedded", "source_mode"}
        or ("batch_embedded" in metadata and type(metadata["batch_embedded"]) is not bool)
        or ("source_mode" in metadata and metadata["source_mode"] != "live_detail_batch")
    ):
        raise ValueError("Unsupported LIVE observation provenance")

    # Provider IDs are not canonical IDs. Never accept a guessed match
    # association into the immutable multi-provider dataset.
    source_id = str(external_match_id)
    if provider_slug == "api_football":
        verified = ExternalMatchId.objects.filter(
            provider=ExternalProvider.API_FOOTBALL,
            match_id=match.pk,
            external_id=source_id,
        ).exists()
    else:
        verified = ProviderMatchLink.objects.filter(
            provider__slug=provider_slug,
            match_id=match.pk,
            external_match_id=source_id,
            is_safe=True,
            is_verified=True,
        ).exists()
    if not verified:
        raise ValueError("Unverified provider-to-canonical match identity")

    response = payload.get("response")
    if not isinstance(response, list) or payload.get("errors"):
        raise ValueError("Unsuccessful or unparseable LIVE provider response")

    try:
        canonical = json.dumps(
            payload, sort_keys=True, ensure_ascii=False,
            separators=(",", ":"), allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ValueError("LIVE payload is not JSON serializable") from exc

    digest = hashlib.sha256(canonical).hexdigest()
    key = f"fixture:{external_match_id}:{capability}"
    semantic = SemanticStatus.SUCCESS if response else SemanticStatus.EMPTY

    with transaction.atomic():
        provider, _ = Provider.objects.get_or_create(
            slug=provider_slug,
            defaults={
                "name": provider_name,
                "source_kind": ProviderSourceKind.DATA_VENDOR,
            },
        )
        # Every successful HTTP fetch is a distinct temporal observation.
        # Even identical payload hashes must retain their new fetch time,
        # so cooldowns and causal history are not silently lost.

        return ProviderRawSnapshot.objects.create(
            provider=provider,
            capability=capability,
            phase=phase,
            endpoint=endpoint,
            request_key=key,
            request_params=parameters,
            external_match_id=str(external_match_id),
            fetched_at=timezone.now(),
            semantic_status=semantic,
            payload=payload,
            payload_size_bytes=len(canonical),
            content_sha256=digest,
            collector_version=collector_version,
            schema_version="raw_v1",
            metadata={
                "canonical_match_id": match.pk,
                "resolution": "verified_external_match_id",
                **(metadata or {}),
            },
        )
