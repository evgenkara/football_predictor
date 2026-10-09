from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace

from django.db import transaction
from django.utils import timezone

from football.models import ExternalMatchId

from provider_data.models import (
    NormalizationAttemptStatus,
    ProviderLineupPlayerObservation,
    ProviderMatchEventObservation,
    ProviderMatchLineupObservation,
    ProviderMatchLink,
    ProviderMatchStatisticsObservation,
    ProviderNormalizationAttempt,
    ProviderRawSnapshot,
)
from provider_data.normalizers.registry import get_normalizer
from provider_data.quality import statistics_quality


@dataclass
class ReplayCounts:
    scanned: int = 0
    accepted: int = 0
    rejected: int = 0
    skipped: int = 0
    errors: int = 0
    last_snapshot_id: int | None = None


class RawReplayService:
    """Memory-bounded, network-free normalization of immutable snapshots."""

    def replay(
        self,
        *,
        provider_slug,
        capability,
        version=None,
        after_id=0,
        limit=None,
        chunk_size=500,
        commit=False,
    ):
        default_version, normalizer = get_normalizer(provider_slug, capability)
        version = version or default_version
        queryset = (
            ProviderRawSnapshot.objects.filter(
                provider__slug=provider_slug,
                capability=capability,
                pk__gt=after_id,
            )
            .select_related("provider")
            .order_by("pk")
        )
        if limit is not None:
            queryset = queryset[:limit]
        counts = ReplayCounts()
        for snapshot in queryset.iterator(chunk_size=chunk_size):
            counts.scanned += 1
            counts.last_snapshot_id = snapshot.pk
            if ProviderNormalizationAttempt.objects.filter(
                snapshot=snapshot,
                capability=capability,
                normalization_version=version,
                status__in=[
                    NormalizationAttemptStatus.SUCCESS,
                    NormalizationAttemptStatus.PARTIAL,
                    NormalizationAttemptStatus.EMPTY,
                ],
            ).exists():
                counts.skipped += 1
                continue
            try:
                link = self._safe_link(snapshot)
                if link is None:
                    counts.rejected += 1
                    if commit:
                        self._record_rejected(snapshot, capability, version, "unverified_match_identity")
                    continue
                output = normalizer(snapshot.payload)
                accepted = len(output.stats) + len(output.lineup.get("players", [])) + len(output.events)
                rejected = len(output.rejected)
                if commit:
                    self._persist(snapshot, link, capability, version, output, accepted, rejected)
                if accepted:
                    counts.accepted += 1
                else:
                    counts.rejected += 1
            except Exception as exc:
                counts.errors += 1
                if commit:
                    self._record_error(snapshot, capability, version, exc)
        return counts

    @staticmethod
    def _safe_link(snapshot):
        link = (
            ProviderMatchLink.objects.filter(
                provider=snapshot.provider,
                external_match_id=snapshot.external_match_id,
                is_safe=True,
                is_verified=True,
            )
            .select_related("match")
            .order_by("-is_verified", "-confidence", "pk")
            .first()
        )
        if link is not None:
            return link
        # API-Football's legacy canonical ID table predates ProviderMatchLink.
        # Its provider/external_id uniqueness is accepted identity evidence;
        # no fuzzy or newly inferred link is admitted here.
        if snapshot.provider.slug == "api_football":
            legacy = ExternalMatchId.objects.filter(
                provider="api_football",
                external_id=snapshot.external_match_id,
            ).select_related("match").first()
            if legacy is not None:
                return SimpleNamespace(match=legacy.match)
        return None
    @transaction.atomic
    def _persist(self, snapshot, link, capability, version, output, accepted, rejected):
        available_at = snapshot.fetched_at
        provenance = {
            key: {
                "provider": snapshot.provider.slug,
                "snapshot_id": snapshot.pk,
                "normalization_version": version,
                "source_available_at": available_at.isoformat(),
            }
            for key in output.stats
        }
        if output.stats:
            quality = statistics_quality(output.stats, conflicts=output.conflicts)
            ProviderMatchStatisticsObservation.objects.get_or_create(
                snapshot=snapshot,
                normalization_version=version,
                defaults={
                    "provider": snapshot.provider,
                    "match": link.match,
                    "external_match_id": snapshot.external_match_id,
                    "stats": output.stats,
                    "conflicts": output.conflicts,
                    "source_types": output.source_types,
                    "provenance": provenance,
                    "source_available_at": available_at,
                    "available_pair_count": quality["available_pair_count"],
                    "conflict_count": len(output.conflicts),
                    "is_complete": quality["is_complete"],
                },
            )
        if output.lineup:
            lineup, created = ProviderMatchLineupObservation.objects.get_or_create(
                snapshot=snapshot,
                normalization_version=version,
                defaults={
                    "provider": snapshot.provider,
                    "match": link.match,
                    "external_match_id": snapshot.external_match_id,
                    "home_formation": output.lineup.get("home_formation", ""),
                    "away_formation": output.lineup.get("away_formation", ""),
                    "home_starter_count": output.lineup.get("home_starter_count", 0),
                    "away_starter_count": output.lineup.get("away_starter_count", 0),
                    "home_squad_count": output.lineup.get("home_squad_count", 0),
                    "away_squad_count": output.lineup.get("away_squad_count", 0),
                    "is_complete": bool(output.lineup.get("is_complete")),
                    "provenance": {
                        "provider": snapshot.provider.slug,
                        "snapshot_id": snapshot.pk,
                        "normalization_version": version,
                    },
                    "source_available_at": available_at,
                },
            )
            if created:
                ProviderLineupPlayerObservation.objects.bulk_create([
                    ProviderLineupPlayerObservation(
                        lineup=lineup,
                        provider=snapshot.provider,
                        match=link.match,
                        external_match_id=snapshot.external_match_id,
                        external_team_id=row.get("external_team_id", ""),
                        external_player_id=row.get("external_player_id", ""),
                        external_player_code=row.get("external_player_code", ""),
                        player_name=row.get("player_name", ""),
                        side=row["side"],
                        row_index=row["row_index"],
                        starter=bool(row.get("starter")),
                        shirt_number=row.get("shirt_number", ""),
                        lineup_position=row.get("lineup_position", ""),
                        position_group=row.get("position_group", ""),
                        metadata=row.get("metadata", {}),
                    )
                    for row in output.lineup.get("players", [])
                ])
        if output.events and not ProviderMatchEventObservation.objects.filter(
            snapshot=snapshot,
            normalization_version=version,
        ).exists():
            ProviderMatchEventObservation.objects.bulk_create([
                ProviderMatchEventObservation(
                    snapshot=snapshot,
                    provider=snapshot.provider,
                    match=link.match,
                    external_match_id=snapshot.external_match_id,
                    normalization_version=version,
                    source_event_time=snapshot.source_event_time,
                    source_available_at=available_at,
                    provenance={
                        "provider": snapshot.provider.slug,
                        "snapshot_id": snapshot.pk,
                        "normalization_version": version,
                    },
                    **row,
                )
                for row in output.events
            ])
        status = (
            NormalizationAttemptStatus.PARTIAL
            if rejected
            else (NormalizationAttemptStatus.SUCCESS if accepted else NormalizationAttemptStatus.EMPTY)
        )
        ProviderNormalizationAttempt.objects.update_or_create(
            snapshot=snapshot,
            capability=capability,
            normalization_version=version,
            defaults={
                "status": status,
                "accepted_count": accepted,
                "rejected_count": rejected,
                "finished_at": timezone.now(),
            },
        )
    @staticmethod
    def _record_rejected(snapshot, capability, version, reason):
        ProviderNormalizationAttempt.objects.update_or_create(
            snapshot=snapshot,
            capability=capability,
            normalization_version=version,
            defaults={
                "status": NormalizationAttemptStatus.REJECTED,
                "rejected_count": 1,
                "error": reason,
                "finished_at": timezone.now(),
            },
        )

    @staticmethod
    def _record_error(snapshot, capability, version, exc):
        ProviderNormalizationAttempt.objects.update_or_create(
            snapshot=snapshot,
            capability=capability,
            normalization_version=version,
            defaults={
                "status": NormalizationAttemptStatus.ERROR,
                "error": f"{type(exc).__name__}: {exc}"[:4000],
                "finished_at": timezone.now(),
            },
        )
