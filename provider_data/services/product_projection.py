from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from django.db import transaction
from django.db.models import Exists, F, OuterRef
from django.utils import timezone

from football.models import ExternalMatchId
from provider_data.models import (
    ProviderCapability,
    ProviderCapabilityCode,
    ProviderMatchEventObservation,
    ProviderMatchLineupObservation,
    ProviderMatchLink,
    ProviderProductProjection,
)
from provider_data.services.match_stats_router import MatchStatisticsRouter, STAT_FIELDS
from provider_data.quality import statistics_quality


PROJECTION_VERSION = "provider_product_v1"


@dataclass(frozen=True)
class ProjectionCandidate:
    match_id: int
    capability: str
    provider_slug: str
    normalization_version: str
    source_snapshot_id: int | None
    source_available_at: object
    data_cutoff: object
    payload: dict
    quality_status: str = "accepted"

    @property
    def content_sha256(self):
        body = json.dumps(
            self.payload,
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(body).hexdigest()


class ProductProjectionService:
    def __init__(self):
        self.statistics_router = MatchStatisticsRouter()

    @staticmethod
    def _priorities(capability):
        return dict(
            ProviderCapability.objects.filter(
                capability=capability,
                status="active",
                provider__is_enabled=True,
            ).values_list("provider__slug", "priority")
        )

    def build(self, match_id, capability, *, cutoff=None):
        cutoff = cutoff or timezone.now()
        if capability == ProviderCapabilityCode.TEAM_MATCH_STATS:
            return self._statistics(match_id, cutoff)
        if capability == ProviderCapabilityCode.LINEUPS:
            return self._lineup(match_id, cutoff)
        if capability == ProviderCapabilityCode.EVENTS:
            return self._events(match_id, cutoff)
        raise ValueError(f"Unsupported product capability: {capability}")

    def _statistics(self, match_id, cutoff):
        routed = self.statistics_router.route(match_id, as_of=cutoff)
        fields = {}
        available = []
        providers = set()
        for name in STAT_FIELDS:
            row = routed.fields[name]
            if row.value is None:
                continue
            providers.add(row.provider)
            if row.source_available_at:
                available.append(row.source_available_at)
            fields[name] = {
                "value": row.value,
                "provider": row.provider,
                "source_id": row.source_id,
                "normalization_version": row.normalization_version,
                "source_available_at": (
                    row.source_available_at.isoformat() if row.source_available_at else None
                ),
                "provenance": row.provenance,
            }
        if not fields or not available:
            return None

        quality = statistics_quality({
            name: item["value"]
            for name, item in fields.items()
        })

        return ProjectionCandidate(
            match_id=match_id,
            capability=ProviderCapabilityCode.TEAM_MATCH_STATS,
            provider_slug=next(iter(providers)) if len(providers) == 1 else "multi",
            normalization_version=MatchStatisticsRouter.VERSION,
            source_snapshot_id=None,
            source_available_at=max(available),
            data_cutoff=cutoff,
            quality_status="accepted" if quality["is_complete"] else "partial",
            payload={"fields": fields},
        )

    def _lineup(self, match_id, cutoff):
        priorities = self._priorities(ProviderCapabilityCode.LINEUPS)
        verified_link, canonical_api_link = self._identity_queries()
        rows = (
            ProviderMatchLineupObservation.objects.filter(
                match_id=match_id,
                provider__slug__in=priorities,
                source_available_at__lte=cutoff,
                snapshot__external_match_id=F("external_match_id"),
            )
            .filter(Exists(verified_link) | Exists(canonical_api_link))
            .select_related("provider", "snapshot")
            .prefetch_related("players")
            .order_by("-source_available_at", "-id")
        )
        candidates = sorted(
            rows,
            key=lambda row: (
                priorities[row.provider.slug], not row.is_complete,
                -(row.source_available_at or row.snapshot.fetched_at).timestamp(), -row.pk,
            ),
        )
        if not candidates:
            return None
        row = candidates[0]
        players = list(row.players.order_by("side", "row_index").values(
            "side", "row_index", "starter", "external_team_id",
            "external_player_id", "external_player_code", "player_name",
            "shirt_number", "lineup_position", "position_group",
        ))
        return ProjectionCandidate(
            match_id=match_id,
            capability=ProviderCapabilityCode.LINEUPS,
            provider_slug=row.provider.slug,
            normalization_version=row.normalization_version,
            source_snapshot_id=row.snapshot_id,
            source_available_at=row.source_available_at or row.snapshot.fetched_at,
            data_cutoff=cutoff,
            quality_status="accepted" if row.is_complete else "partial",
            payload={
                "home_formation": row.home_formation,
                "away_formation": row.away_formation,
                "home_starter_count": row.home_starter_count,
                "away_starter_count": row.away_starter_count,
                "home_squad_count": row.home_squad_count,
                "away_squad_count": row.away_squad_count,
                "players": players,
                "provenance": row.provenance,
            },
        )

    def _events(self, match_id, cutoff):
        priorities = self._priorities(ProviderCapabilityCode.EVENTS)
        verified_link, canonical_api_link = self._identity_queries()
        heads = list(
            ProviderMatchEventObservation.objects.filter(
                match_id=match_id,
                provider__slug__in=priorities,
                source_available_at__lte=cutoff,
                snapshot__external_match_id=F("external_match_id"),
            ).filter(
                Exists(verified_link) | Exists(canonical_api_link),
            ).select_related("provider").order_by("-source_available_at", "-id")
        )
        if not heads:
            return None
        head = min(
            heads,
            key=lambda row: (
                priorities[row.provider.slug], -row.source_available_at.timestamp(), -row.pk,
            ),
        )
        rows = ProviderMatchEventObservation.objects.filter(
            snapshot_id=head.snapshot_id,
            normalization_version=head.normalization_version,
        ).order_by("event_index")
        events = list(rows.values(
            "event_index", "external_event_id", "minute", "added_time",
            "event_type", "event_subtype", "side", "external_team_id",
            "external_player_id", "player_name", "related_player_id",
            "related_player_name", "home_score", "away_score", "details",
        ))
        return ProjectionCandidate(
            match_id=match_id,
            capability=ProviderCapabilityCode.EVENTS,
            provider_slug=head.provider.slug,
            normalization_version=head.normalization_version,
            source_snapshot_id=head.snapshot_id,
            source_available_at=head.source_available_at,
            data_cutoff=cutoff,
            payload={"events": events, "provenance": head.provenance},
        )

    @staticmethod
    def _identity_queries():
        return (
            ProviderMatchLink.objects.filter(
                provider_id=OuterRef("provider_id"),
                match_id=OuterRef("match_id"),
                external_match_id=OuterRef("external_match_id"),
                is_safe=True,
                is_verified=True,
            ),
            ExternalMatchId.objects.filter(
                provider="api_football",
                match_id=OuterRef("match_id"),
                external_id=OuterRef("external_match_id"),
            ),
        )

    @transaction.atomic
    def persist(self, candidate):
        row, created = ProviderProductProjection.objects.get_or_create(
            match_id=candidate.match_id,
            capability=candidate.capability,
            projection_version=PROJECTION_VERSION,
            content_sha256=candidate.content_sha256,
            defaults={
                "provider_slug": candidate.provider_slug,
                "normalization_version": candidate.normalization_version,
                "source_snapshot_id": candidate.source_snapshot_id,
                "source_available_at": candidate.source_available_at,
                "data_cutoff": candidate.data_cutoff,
                "payload": candidate.payload,
                "quality_status": candidate.quality_status,
                "is_current": True,
            },
        )
        ProviderProductProjection.objects.filter(
            match_id=candidate.match_id,
            capability=candidate.capability,
            projection_version=PROJECTION_VERSION,
            is_current=True,
        ).exclude(pk=row.pk).update(is_current=False)
        if not row.is_current:
            row.is_current = True
            row.save(update_fields=["is_current"])
        return row, created
