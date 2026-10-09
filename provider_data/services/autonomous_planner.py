from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta

from django.db import transaction
from django.db.models import Exists, F, OuterRef
from django.utils import timezone

from football.models import ExternalMatchId, Match, RawMatchData
from provider_data.models import (
    CapabilityStatus,
    CollectionLane,
    CollectionTaskStatus,
    ProviderCapability,
    ProviderCapabilityCode,
    ProviderCollectionTask,
    ProviderEndpoint,
    ProviderMatchEventObservation,
    ProviderMatchLineupObservation,
    ProviderMatchLink,
)
from provider_data.normalizers.registry import NORMALIZERS
from provider_data.quality import events_are_usable, statistics_quality
from provider_data.services.match_stats_router import MatchStatisticsRouter
from provider_data.services.quota import QuotaManager


LIVE_STATUSES = frozenset({
    "live", "in_progress", "first_half", "second_half", "halftime",
    "extra_time", "penalties",
})
FINAL_STATUSES = frozenset({
    "finished", "after_extra_time", "after_penalties", "awarded",
})

CAPABILITIES = (
    ProviderCapabilityCode.TEAM_MATCH_STATS,
    ProviderCapabilityCode.LINEUPS,
    ProviderCapabilityCode.EVENTS,
)

ACTIVE_TASK_STATUSES = (
    CollectionTaskStatus.PENDING,
    CollectionTaskStatus.RETRY,
    CollectionTaskStatus.LEASED,
)


@dataclass(frozen=True)
class DataGap:
    match_id: int
    capability: str
    lane: str
    reason: str
    expected_gain: float
    base_priority: int
    freshness_deadline: object | None


@dataclass(frozen=True)
class ProviderChoice:
    provider_slug: str
    endpoint_id: int
    external_match_id: str
    quota_cost: int
    remaining_units: int | None
    spendable_units: int | None
    score: tuple


@dataclass
class PlanningResult:
    scanned_matches: int = 0
    gaps: int = 0
    selected: int = 0
    created: int = 0
    existing: int = 0
    blocked: int = 0
    tasks: list[dict] = field(default_factory=list)
    quota_estimate: dict[str, int] = field(default_factory=dict)


class AutonomousCollectionPlanner:
    """Discover quality/freshness gaps and create one economical v2 task.

    Real-provider transport is fail-closed until an operator has stopped the
    overlapping legacy collector and marks the endpoint ``collection_owner``
    as ``v2``. This makes the hand-off explicit instead of allowing two quota
    ledgers to charge the same request.
    """

    def __init__(self, *, quota=None):
        self.quota = quota or QuotaManager()
        self.stats_router = MatchStatisticsRouter()

    def plan(
        self,
        *,
        now=None,
        past_days=365,
        future_days=14,
        limit=500,
        commit=False,
    ):
        now = now or timezone.now()
        matches = self._ordered_matches(
            now=now, past_days=past_days, future_days=future_days, limit=limit,
        )
        result = PlanningResult(scanned_matches=len(matches))
        allocated_by_provider = {}
        for match in matches:
            for gap in self._gaps(match, now):
                result.gaps += 1
                if ProviderCollectionTask.objects.filter(
                    match_id=match.pk,
                    capability=gap.capability,
                    status__in=ACTIVE_TASK_STATUSES,
                ).exists():
                    result.existing += 1
                    continue
                choice = self._choose_provider(
                    match, gap, now, allocated_by_provider=allocated_by_provider,
                )
                if choice is None:
                    result.blocked += 1
                    result.tasks.append({
                        "match_id": match.pk,
                        "capability": gap.capability,
                        "lane": gap.lane,
                        "gap": gap.reason,
                        "status": "blocked_no_safe_provider_or_quota",
                    })
                    continue
                result.selected += 1
                allocated_by_provider[choice.provider_slug] = (
                    allocated_by_provider.get(choice.provider_slug, 0)
                    + choice.quota_cost
                )
                result.quota_estimate[choice.provider_slug] = (
                    result.quota_estimate.get(choice.provider_slug, 0)
                    + choice.quota_cost
                )
                item = {
                    "match_id": match.pk,
                    "capability": gap.capability,
                    "lane": gap.lane,
                    "gap": gap.reason,
                    "provider": choice.provider_slug,
                    "endpoint_id": choice.endpoint_id,
                    "external_match_id": choice.external_match_id,
                    "quota_cost": choice.quota_cost,
                    "remaining_units": choice.remaining_units,
                    "spendable_units": choice.spendable_units,
                    "status": "planned",
                }
                if commit:
                    task, created = self._create_task(match, gap, choice, now)
                    item.update(task_id=task.pk, status="created" if created else "existing")
                    result.created += int(created)
                    result.existing += int(not created)
                result.tasks.append(item)
        return result

    @staticmethod
    def _ordered_matches(*, now, past_days, future_days, limit):
        if limit <= 0:
            return []
        base = Match.objects.filter(
            start_timestamp__gte=now - timedelta(days=past_days),
            start_timestamp__lt=now + timedelta(days=future_days),
        ).only("id", "status", "start_timestamp")
        groups = (
            base.filter(status__in=LIVE_STATUSES).order_by("start_timestamp", "pk"),
            base.filter(
                start_timestamp__gte=now,
            ).exclude(status__in=LIVE_STATUSES).order_by("start_timestamp", "pk"),
            base.filter(
                start_timestamp__lt=now,
                start_timestamp__gte=now - timedelta(days=7),
            ).exclude(status__in=LIVE_STATUSES).order_by("-start_timestamp", "pk"),
            base.filter(
                start_timestamp__lt=now - timedelta(days=7),
            ).exclude(status__in=LIVE_STATUSES).order_by("-start_timestamp", "pk"),
        )
        rows = []
        seen = set()
        for queryset in groups:
            for match in queryset[:limit]:
                if match.pk in seen:
                    continue
                rows.append(match)
                seen.add(match.pk)
                if len(rows) >= limit:
                    return rows
        return rows

    def _gaps(self, match, now):
        lane = self._lane(match, now)
        if lane is None:
            return ()
        capabilities = (
            (ProviderCapabilityCode.LINEUPS,)
            if lane == CollectionLane.PREMATCH
            else CAPABILITIES
        )
        return tuple(
            gap for capability in capabilities
            if (gap := self._gap(match, capability, lane, now)) is not None
        )

    @staticmethod
    def _lane(match, now):
        status = (match.status or "").strip().lower()
        if status in LIVE_STATUSES:
            return CollectionLane.LIVE
        if status in FINAL_STATUSES or match.start_timestamp < now - timedelta(hours=4):
            return CollectionLane.HISTORICAL
        if now <= match.start_timestamp < now + timedelta(days=14):
            return CollectionLane.PREMATCH
        return None

    def _gap(self, match, capability, lane, now):
        available_at = None
        complete = False
        usable = False
        if capability == ProviderCapabilityCode.TEAM_MATCH_STATS:
            routed = self.stats_router.route(match.pk, as_of=now)
            values = {
                name: row.value
                for name, row in routed.fields.items()
                if row.value is not None
            }
            quality = statistics_quality(values)
            complete = quality["is_complete"]
            usable = quality["is_usable"]
            dates = [
                row.source_available_at for row in routed.fields.values()
                if row.source_available_at is not None
            ]
            available_at = max(dates) if dates else None
        elif capability == ProviderCapabilityCode.LINEUPS:
            row = (
                self._admitted(
                    ProviderMatchLineupObservation.objects.filter(match=match)
                )
                .order_by("-source_available_at", "-pk").first()
            )
            if row:
                complete = usable = row.is_complete
                available_at = row.source_available_at or row.snapshot.fetched_at
            else:
                legacy = RawMatchData.objects.filter(
                    match=match, data_type=RawMatchData.DataType.LINEUPS,
                ).only("fetched_at").order_by("-fetched_at").first()
                if legacy:
                    # Legacy rows have no canonical lineup quality fields. They
                    # suppress duplicate collection while fresh, but are not
                    # represented as proven complete.
                    usable = True
                    available_at = legacy.fetched_at
        else:
            rows = list(
                self._admitted(
                    ProviderMatchEventObservation.objects.filter(match=match)
                )
                .order_by("-source_available_at", "-pk")[:200]
            )
            if rows:
                usable = events_are_usable({"event_type": row.event_type} for row in rows)
                complete = usable
                available_at = max(row.source_available_at for row in rows)
            else:
                legacy = RawMatchData.objects.filter(
                    match=match,
                    data_type__in=[RawMatchData.DataType.EVENT, RawMatchData.DataType.INCIDENTS],
                ).only("fetched_at").order_by("-fetched_at").first()
                if legacy:
                    usable = True
                    available_at = legacy.fetched_at

        max_age = self._max_age(lane, capability)
        freshness_deadline = now - max_age
        if complete and available_at and available_at >= freshness_deadline:
            return None
        if lane == CollectionLane.HISTORICAL and complete:
            # Final data is immutable enough for collection purposes; do not
            # spend backfill quota merely because it is old.
            return None
        if not usable:
            reason, gain = "missing", 1.0
        elif not complete:
            reason, gain = "partial", 0.6
        else:
            reason, gain = "stale", 0.25
        age_days = max(0, (now - match.start_timestamp).days)
        if lane == CollectionLane.LIVE:
            priority = 10
        elif lane == CollectionLane.PREMATCH:
            priority = 20
        elif age_days <= 7 and reason in {"missing", "partial"}:
            priority = 30
        elif reason == "stale":
            priority = 40
        else:
            priority = 50
        return DataGap(
            match.pk, capability, lane, reason, gain, priority,
            freshness_deadline,
        )

    @staticmethod
    def _admitted(queryset):
        verified_link = ProviderMatchLink.objects.filter(
            provider_id=OuterRef("provider_id"),
            match_id=OuterRef("match_id"),
            external_match_id=OuterRef("external_match_id"),
            is_safe=True,
            is_verified=True,
        )
        canonical_api_link = ExternalMatchId.objects.filter(
            provider="api_football",
            match_id=OuterRef("match_id"),
            external_id=OuterRef("external_match_id"),
        )
        return queryset.filter(
            snapshot__external_match_id=F("external_match_id"),
        ).filter(Exists(verified_link) | Exists(canonical_api_link))

    @staticmethod
    def _max_age(lane, capability):
        if lane == CollectionLane.LIVE:
            return timedelta(minutes=2)
        if lane == CollectionLane.PREMATCH:
            return timedelta(hours=2)
        return timedelta(days=30)

    def _choose_provider(self, match, gap, now, *, allocated_by_provider):
        phase_field = {
            CollectionLane.LIVE: "supports_live",
            CollectionLane.PREMATCH: "supports_prematch",
            CollectionLane.HISTORICAL: "supports_postmatch",
        }[gap.lane]
        if (
            gap.lane == CollectionLane.HISTORICAL
            and match.start_timestamp < now - timedelta(days=7)
        ):
            phase_field = "supports_history"
        capabilities = ProviderCapability.objects.filter(
            capability=gap.capability,
            status=CapabilityStatus.ACTIVE,
            provider__is_enabled=True,
            **{phase_field: True},
        ).select_related("provider")
        choices = []
        for capability in capabilities:
            provider = capability.provider
            if (provider.slug, gap.capability) not in NORMALIZERS:
                continue
            endpoint = ProviderEndpoint.objects.filter(
                provider=provider,
                capability=gap.capability,
                is_enabled=True,
                metadata__collection_owner="v2",
            ).exclude(metadata__implementation_status="unsupported").order_by(
                "quota_cost", "pk",
            ).first()
            if endpoint is None:
                continue
            external_id = self._safe_external_id(provider.slug, provider.pk, match.pk)
            if not external_id:
                continue
            decision = self.quota.inspect(
                endpoint,
                lane=gap.lane,
                is_critical=(gap.lane == CollectionLane.LIVE),
                now=now,
            )
            if not decision.allowed:
                continue
            cost = int(endpoint.quota_cost)
            reserves = list(
                endpoint.provider.quota_policies.filter(
                    pk__in=decision.policy_ids,
                ).values_list("reserve_units", flat=True)
            )
            spendable = (
                None if decision.remaining_units is None
                else max(0, decision.remaining_units - max(reserves or [0]))
            )
            allocated = allocated_by_provider.get(provider.slug, 0)
            if spendable is not None and allocated + cost > spendable:
                continue
            score = (
                cost / max(gap.expected_gain, 0.01),
                int(capability.priority),
                provider.slug,
                endpoint.pk,
            )
            choices.append(ProviderChoice(
                provider.slug, endpoint.pk, external_id, cost,
                decision.remaining_units, spendable, score,
            ))
        return min(choices, key=lambda row: row.score) if choices else None

    @staticmethod
    def _safe_external_id(provider_slug, provider_id, match_id):
        link = ProviderMatchLink.objects.filter(
            provider_id=provider_id,
            match_id=match_id,
            is_safe=True,
            is_verified=True,
        ).order_by("-is_verified", "-confidence", "pk").first()
        if link:
            return link.external_match_id
        if provider_slug == "api_football":
            return (
                ExternalMatchId.objects.filter(
                    provider="api_football", match_id=match_id,
                ).values_list("external_id", flat=True).first()
                or ""
            )
        return ""

    @staticmethod
    @transaction.atomic
    def _create_task(match, gap, choice, now):
        # The canonical match row is the cross-provider intent lock. Concurrent
        # planners therefore cannot enqueue two providers for the same gap.
        match = Match.objects.select_for_update().get(pk=match.pk)
        existing = ProviderCollectionTask.objects.filter(
            match=match,
            capability=gap.capability,
            status__in=ACTIVE_TASK_STATUSES,
        ).order_by("pk").first()
        if existing is not None:
            return existing, False
        endpoint = ProviderEndpoint.objects.select_related("provider").get(
            pk=choice.endpoint_id,
        )
        interval = AutonomousCollectionPlanner._max_age(gap.lane, gap.capability)
        if gap.lane == CollectionLane.HISTORICAL and gap.reason in {"missing", "partial"}:
            interval = timedelta(days=1)
        bucket_seconds = max(60, int(interval.total_seconds()))
        bucket = int(now.timestamp()) // bucket_seconds
        dedupe_key = (
            f"v2:{match.pk}:{gap.capability}:{choice.external_match_id}:{bucket}"
        )
        params = {}
        path_values = {}
        if "{match_id}" in endpoint.path_template:
            path_values["match_id"] = choice.external_match_id
        else:
            parameter = endpoint.metadata.get("match_identity_param")
            if not parameter:
                raise ValueError(f"missing_match_identity_param:{endpoint}")
            params[str(parameter)] = choice.external_match_id
        if path_values:
            params["path_values"] = path_values
        return ProviderCollectionTask.objects.get_or_create(
            provider=endpoint.provider,
            endpoint=endpoint,
            dedupe_key=dedupe_key,
            defaults={
                "match": match,
                "capability": gap.capability,
                "lane": gap.lane,
                "request_params": params,
                "due_at": now,
                "freshness_deadline": gap.freshness_deadline,
                "expected_gain": gap.expected_gain,
                "base_priority": gap.base_priority,
                "checkpoint": {
                    "gap_reason": gap.reason,
                    "identity": {"external_match_id": choice.external_match_id},
                    "planner": "autonomous_v2_2",
                },
            },
        )
