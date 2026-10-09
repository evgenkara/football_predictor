from __future__ import annotations

from dataclasses import dataclass, field

from django.db.models import Exists, F, OuterRef

from football.models import ExternalMatchId
from football.models import MatchStatistics
from provider_data.models import (
    ProviderCapability,
    ProviderCapabilityCode,
    ProviderMatchStatisticsObservation,
    ProviderMatchLink,
)


STAT_FIELDS = (
    "home_shots",
    "away_shots",
    "home_shots_on_goal",
    "away_shots_on_goal",
    "home_shots_off_goal",
    "away_shots_off_goal",
    "home_blocked_shots",
    "away_blocked_shots",
    "home_shots_inside_box",
    "away_shots_inside_box",
    "home_shots_outside_box",
    "away_shots_outside_box",
    "home_possession",
    "away_possession",
    "home_corners",
    "away_corners",
    "home_offsides",
    "away_offsides",
    "home_fouls",
    "away_fouls",
    "home_yellow_cards",
    "away_yellow_cards",
    "home_red_cards",
    "away_red_cards",
    "home_goalkeeper_saves",
    "away_goalkeeper_saves",
    "home_passes",
    "away_passes",
    "home_passes_accurate",
    "away_passes_accurate",
)


CORE_FIELDS = (
    "home_shots",
    "away_shots",
    "home_shots_on_goal",
    "away_shots_on_goal",
    "home_shots_off_goal",
    "away_shots_off_goal",
    "home_blocked_shots",
    "away_blocked_shots",
    "home_shots_inside_box",
    "away_shots_inside_box",
    "home_shots_outside_box",
    "away_shots_outside_box",
    "home_possession",
    "away_possession",
    "home_corners",
    "away_corners",
    "home_fouls",
    "away_fouls",
    "home_yellow_cards",
    "away_yellow_cards",
    "home_goalkeeper_saves",
    "away_goalkeeper_saves",
    "home_passes",
    "away_passes",
    "home_passes_accurate",
    "away_passes_accurate",
)


@dataclass(frozen=True)
class RoutedField:
    value: object | None
    provider: str | None
    source_id: int | None = None
    normalization_version: str | None = None
    source_available_at: object | None = None
    provenance: dict = field(default_factory=dict)


@dataclass
class RoutedMatchStatistics:
    match_id: int

    fields: dict[str, RoutedField] = field(
        default_factory=dict
    )

    def value(self, name):
        item = self.fields.get(name)

        return (
            item.value
            if item
            else None
        )

    def provider(self, name):
        item = self.fields.get(name)

        return (
            item.provider
            if item
            else None
        )

    @property
    def available_count(self):
        return sum(
            1
            for x in self.fields.values()
            if x.value is not None
        )

    @property
    def core_complete(self):
        return all(
            self.value(name) is not None
            for name in CORE_FIELDS
        )

    @property
    def providers_used(self):
        return {
            x.provider
            for x in self.fields.values()
            if x.provider
        }

class MatchStatisticsRouter:
    """
    Capability-driven field router v2.

    It preserves the legacy API-Football `MatchStatistics` source while adding
    every active provider with canonical statistics observations. Values are
    selected, never averaged or merged. Conflicted fields are ineligible and
    every result carries provider/version/availability provenance.
    """

    VERSION = "provider_capability_router_v2"

    @staticmethod
    def _unique_match_ids(match_ids):
        return list(dict.fromkeys(int(value) for value in match_ids))

    @staticmethod
    def _priorities():
        values = {"api_football": 10}
        rows = ProviderCapability.objects.filter(
            capability=ProviderCapabilityCode.TEAM_MATCH_STATS,
            status="active",
            provider__is_enabled=True,
        ).values_list("provider__slug", "priority")
        for slug, priority in rows:
            values[slug] = int(priority)
        return values

    def _route_candidates(self, match_id, candidates):
        result = RoutedMatchStatistics(match_id=match_id)
        ordered = sorted(
            candidates,
            key=lambda row: (row["priority"], row["provider"], -row["source_id"]),
        )
        for name in STAT_FIELDS:
            selected = None
            for candidate in ordered:
                if name in candidate["conflicts"]:
                    continue
                value = candidate["values"].get(name)
                if value is not None:
                    selected = RoutedField(
                        value=value,
                        provider=candidate["provider"],
                        source_id=candidate["source_id"],
                        normalization_version=candidate["version"],
                        source_available_at=candidate["available_at"],
                        provenance=candidate["provenance"].get(name, {}),
                    )
                    break
            result.fields[name] = selected or RoutedField(None, None)
        return result

    def route(self, match_id, *, as_of=None, **_ignored):
        return self.bulk_route([match_id], as_of=as_of)[int(match_id)]

    def iter_route(self, match_ids, *, chunk_size=2000, as_of=None):
        values = self._unique_match_ids(match_ids)
        for start in range(0, len(values), chunk_size):
            chunk = values[start:start + chunk_size]
            routed = self.bulk_route(chunk, as_of=as_of)
            for match_id in chunk:
                yield match_id, routed[match_id]

    def bulk_route(self, match_ids, *, as_of=None):
        match_ids = self._unique_match_ids(match_ids)
        if not match_ids:
            return {}
        priorities = self._priorities()
        candidates = {match_id: [] for match_id in match_ids}

        api_rows = MatchStatistics.objects.filter(
            match_id__in=match_ids,
            provider="api_football",
        ).select_related("raw_source")
        if as_of is not None:
            api_rows = api_rows.filter(raw_source__fetched_at__lte=as_of)
        for row in api_rows:
            available_at = row.raw_source.fetched_at
            candidates[row.match_id].append({
                "provider": "api_football",
                "priority": priorities.get("api_football", 10),
                "source_id": row.pk,
                "version": "legacy_api_football_v1",
                "available_at": available_at,
                "values": {name: getattr(row, name, None) for name in STAT_FIELDS},
                "conflicts": {},
                "provenance": {
                    name: {
                        "provider": "api_football",
                        "raw_source_id": row.raw_source_id,
                        "source_available_at": available_at.isoformat(),
                    }
                    for name in STAT_FIELDS if getattr(row, name, None) is not None
                },
            })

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
        provider_rows = ProviderMatchStatisticsObservation.objects.filter(
            match_id__in=match_ids,
            provider__slug__in=priorities,
            snapshot__external_match_id=F("external_match_id"),
        ).filter(
            Exists(verified_link) | Exists(canonical_api_link),
        ).select_related("provider", "snapshot").order_by(
            "match_id", "provider_id", "-source_available_at", "-id",
        )
        if as_of is not None:
            provider_rows = provider_rows.filter(source_available_at__lte=as_of)
        seen = set()
        for row in provider_rows:
            key = (row.match_id, row.provider_id)
            if key in seen:
                continue
            seen.add(key)
            candidates[row.match_id].append({
                "provider": row.provider.slug,
                "priority": priorities[row.provider.slug],
                "source_id": row.pk,
                "version": row.normalization_version,
                "available_at": row.source_available_at or row.snapshot.fetched_at,
                "values": row.stats or {},
                "conflicts": row.conflicts or {},
                "provenance": row.provenance or {},
            })
        return {
            match_id: self._route_candidates(match_id, candidates[match_id])
            for match_id in match_ids
        }
