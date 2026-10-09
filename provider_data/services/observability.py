from __future__ import annotations

from django.db.models import Avg, Count, Exists, OuterRef, Q, Sum
from django.utils import timezone

from football.models import MatchStatistics, RawMatchData
from provider_data.models import (
    Provider,
    ProviderCollectionTask,
    ProviderMatchEventObservation,
    ProviderMatchLineupObservation,
    ProviderMatchStatisticsObservation,
    ProviderNormalizationAttempt,
    ProviderQuotaWindow,
    ProviderRawSnapshot,
    ProviderRequestMetric,
)
from provider_data.services.coverage_audit import _api_covered, _normalized_source_sets


def provider_pipeline_report(*, now=None):
    now = now or timezone.now()
    providers = []
    for provider in Provider.objects.order_by("slug"):
        windows = ProviderQuotaWindow.objects.filter(
            policy__provider=provider,
            window_end__gt=now,
        ).select_related("policy", "policy__endpoint")
        quota = []
        for window in windows:
            configured = window.policy.limit_units
            remaining = None
            if not window.policy.is_unlimited and configured is not None:
                remaining = max(0, configured - window.used_units)
            if window.observed_remaining is not None:
                remaining = (
                    window.observed_remaining
                    if remaining is None
                    else min(remaining, window.observed_remaining)
                )
            quota.append({
                "policy": window.policy.name,
                "endpoint": window.policy.endpoint.key if window.policy.endpoint else None,
                "lane": window.policy.lane or "all",
                "window_kind": window.policy.window_kind,
                "limit": None if window.policy.is_unlimited else configured,
                "unlimited": window.policy.is_unlimited,
                "used": window.used_units,
                "remaining": remaining,
                "reset_at": window.window_end,
                "status": window.status,
                "cooldown_until": window.cooldown_until,
            })
        metrics = ProviderRequestMetric.objects.filter(
            reservation__provider=provider,
        ).aggregate(
            requests=Count("id"),
            errors=Count("id", filter=Q(semantic_status__in=["error", "forbidden"])),
            rate_limited=Count("id", filter=Q(http_status=429)),
            successes=Count("id", filter=Q(semantic_status__in=["success", "partial"])),
            empty=Count("id", filter=Q(semantic_status="empty")),
            average_latency_ms=Avg("latency_ms"),
        )
        coverage = list(
            ProviderRawSnapshot.objects.filter(provider=provider)
            .values("capability", "semantic_status")
            .annotate(receipts=Count("id"), matches=Count("external_match_id", distinct=True))
            .order_by("capability", "semantic_status")
        )
        normalized = list(
            ProviderNormalizationAttempt.objects.filter(snapshot__provider=provider)
            .values("capability", "normalization_version", "status")
            .annotate(
                attempts=Count("id"),
                accepted=Sum("accepted_count"),
                rejected=Sum("rejected_count"),
            )
            .order_by("capability", "normalization_version", "status")
        )
        queue = list(
            ProviderCollectionTask.objects.filter(provider=provider)
            .values("lane", "status")
            .annotate(tasks=Count("id"))
            .order_by("lane", "status")
        )
        providers.append({
            "provider": provider.slug,
            "enabled": provider.is_enabled,
            "quota": quota,
            "requests": metrics,
            "coverage": coverage,
            "normalization": normalized,
            "queue": queue,
        })

    incremental = {}
    for label, capability in (
        ("statistics", "team_match_stats"),
        ("lineups", "lineups"),
        ("events", "events"),
    ):
        sources = _normalized_source_sets(capability)
        candidates = set().union(*sources.values()) if sources else set()
        api_usable = _api_covered(capability, candidates)
        per_provider = {
            provider: ids - api_usable for provider, ids in sources.items()
        }
        union = set().union(*per_provider.values()) if per_provider else set()
        incremental[label] = {
            "by_provider": [
                {"provider__slug": provider, "matches": len(ids)}
                for provider, ids in sorted(per_provider.items())
            ],
            "deduplicated_union_matches": len(union),
            "cross_provider_duplicates_removed": (
                sum(map(len, per_provider.values())) - len(union)
            ),
        }
    return {
        "generated_at": now,
        "providers": providers,
        "incremental_coverage_beyond_api_football": incremental,
    }
