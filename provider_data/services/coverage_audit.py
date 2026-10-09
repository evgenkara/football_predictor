from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta

from django.db import connection
from django.db.models import Exists, F, OuterRef, Q
from django.utils import timezone

from football.models import ExternalMatchId, Match, MatchStatistics, RawMatchData
from provider_data.models import (
    CapabilityStatus,
    ProviderCapability,
    ProviderMatchEventObservation,
    ProviderMatchLineupObservation,
    ProviderMatchLink,
    ProviderMatchStatisticsObservation,
    ProviderLineupPlayerObservation,
    ProviderRawSnapshot,
)
from provider_data.normalizers.api_football import normalize_events, normalize_lineups
from provider_data.normalizers.registry import get_normalizer
from provider_data.quality import events_are_usable, lineup_quality, statistics_quality


API_STAT_NAMES = tuple(
    field.name[5:]
    for field in MatchStatistics._meta.fields
    if field.name.startswith("home_")
    and any(other.name == f"away_{field.name[5:]}" for other in MatchStatistics._meta.fields)
)


def _match_stats_dict(row):
    result = {}
    for name in API_STAT_NAMES:
        result[f"home_{name}"] = row.get(f"home_{name}")
        result[f"away_{name}"] = row.get(f"away_{name}")
    return result


def _fixture_ids(payload):
    ids = set()
    if not isinstance(payload, dict):
        return ids
    candidates = payload.get("response") or []
    if isinstance(candidates, dict):
        candidates = [candidates]
    for row in candidates if isinstance(candidates, list) else []:
        if not isinstance(row, dict):
            continue
        fixture = row.get("fixture") or {}
        value = fixture.get("id") if isinstance(fixture, dict) else None
        if value is not None:
            ids.add(str(value))
    return ids


def raw_payload_matches(payload, expected_external_id):
    """Reject explicit fixture mismatches.

    Event/lineup endpoint rows do not always repeat the fixture ID; those rows
    are bound through the canonical ExternalMatchId relation instead.
    """
    fixture_ids = _fixture_ids(payload)
    return not fixture_ids or str(expected_external_id) in fixture_ids


def _api_usable(capability, match_ids=None):
    requested = set(match_ids) if match_ids is not None else None
    if capability == "team_match_stats":
        queryset = MatchStatistics.objects.filter(provider="api_football")
        if requested is not None:
            queryset = queryset.filter(match_id__in=requested)
        fields = ["match_id"] + [
            f"{side}_{name}" for name in API_STAT_NAMES for side in ("home", "away")
        ]
        return {
            row["match_id"]
            for row in queryset.values(*fields).iterator(chunk_size=2000)
            if statistics_quality(_match_stats_dict(row))["is_usable"]
        }

    data_type = {
        "lineups": RawMatchData.DataType.LINEUPS,
        "events": RawMatchData.DataType.EVENT,
    }[capability]
    queryset = RawMatchData.objects.filter(
        provider="api_football", data_type=data_type,
        # Empty endpoint envelopes are observed RAW, not usable content. Do
        # this JSONB predicate in PostgreSQL before streaming payloads.
        data__response__0__isnull=False,
    )
    if requested is not None:
        queryset = queryset.filter(match_id__in=requested)
    external_ids = dict(
        ExternalMatchId.objects.filter(
            provider="api_football", match_id__in=queryset.values("match_id"),
        ).values_list("match_id", "external_id")
    )
    usable = set()
    for row in queryset.values("match_id", "data").iterator(chunk_size=1000):
        external_id = external_ids.get(row["match_id"])
        if external_id is None or not raw_payload_matches(row["data"], external_id):
            continue
        output = normalize_lineups(row["data"]) if capability == "lineups" else normalize_events(row["data"])
        useful = (
            lineup_quality(output.lineup.get("players"))["is_complete"]
            if capability == "lineups"
            else events_are_usable(output.events)
        )
        if useful:
            usable.add(row["match_id"])
    return usable


def _api_covered(capability, match_ids):
    return _api_usable(capability, match_ids)


def _output_usable(capability, output):
    if capability == "team_match_stats":
        return statistics_quality(output.stats, conflicts=output.conflicts)["is_usable"]
    if capability == "lineups":
        return lineup_quality(output.lineup.get("players"))["is_complete"]
    if capability == "events":
        return events_are_usable(output.events)
    return False


@dataclass
class ReplayCoverage:
    provider: str
    capability: str
    normalizer_version: str
    receipts: int = 0
    parsed_receipts: int = 0
    rejected_receipts: int = 0
    safe_identity_receipts: int = 0
    verified_identity_receipts: int = 0
    canonical_matches: set[int] = field(default_factory=set)
    safe_matches: set[int] = field(default_factory=set)
    verified_matches: set[int] = field(default_factory=set)
    incremental_matches: set[int] = field(default_factory=set)
    production_admitted_matches: set[int] = field(default_factory=set)

    def as_dict(self):
        return {
            "provider": self.provider,
            "capability": self.capability,
            "normalizer_version": self.normalizer_version,
            "observed_receipts": self.receipts,
            "usable_receipts": self.parsed_receipts,
            "receipts": self.receipts,
            "parsed_receipts": self.parsed_receipts,
            "rejected_receipts": self.rejected_receipts,
            "safe_identity_receipts": self.safe_identity_receipts,
            "verified_identity_receipts": self.verified_identity_receipts,
            "usable_canonical_matches": len(self.canonical_matches),
            "canonical_matches": len(self.canonical_matches),
            "safe_matches": len(self.safe_matches),
            "verified_matches": len(self.verified_matches),
            "production_admitted_matches": len(self.production_admitted_matches),
            "incremental_matches_beyond_api_football": len(self.incremental_matches),
        }


def audit_replay_coverage(*, provider_slug, capability, chunk_size=100):
    version, normalizer = get_normalizer(provider_slug, capability)
    result = ReplayCoverage(provider_slug, capability, version)
    admitted = ProviderCapability.objects.filter(
        provider__slug=provider_slug,
        capability=capability,
        status=CapabilityStatus.ACTIVE,
    ).exists()
    queryset = ProviderRawSnapshot.objects.filter(
        provider__slug=provider_slug,
        capability=capability,
        semantic_status__in=["success", "partial"],
    ).order_by("pk").values("pk", "external_match_id", "payload")
    batch = []

    def consume(rows):
        external_ids = {row["external_match_id"] for row in rows if row["external_match_id"]}
        links = {}
        for link in ProviderMatchLink.objects.filter(
            provider__slug=provider_slug,
            external_match_id__in=external_ids,
            is_safe=True,
        ).order_by("external_match_id", "-is_verified", "-confidence", "pk"):
            links.setdefault(link.external_match_id, link)
        usable_match_ids = []
        for row in rows:
            result.receipts += 1
            try:
                useful = _output_usable(capability, normalizer(row["payload"]))
            except Exception:
                useful = False
            if not useful:
                result.rejected_receipts += 1
                continue
            result.parsed_receipts += 1
            link = links.get(row["external_match_id"])
            if link is None:
                continue
            result.safe_identity_receipts += 1
            result.verified_identity_receipts += int(link.is_verified)
            result.canonical_matches.add(link.match_id)
            result.safe_matches.add(link.match_id)
            if link.is_verified:
                result.verified_matches.add(link.match_id)
                if admitted:
                    result.production_admitted_matches.add(link.match_id)
            usable_match_ids.append(link.match_id)
        result.incremental_matches.update(
            set(usable_match_ids) - _api_covered(capability, usable_match_ids)
        )

    for row in queryset.iterator(chunk_size=chunk_size):
        batch.append(row)
        if len(batch) >= chunk_size:
            consume(batch)
            batch.clear()
    if batch:
        consume(batch)
    return result


def _period_filter(queryset, cutoff):
    return queryset if cutoff is None else queryset.filter(match__start_timestamp__gte=cutoff)


def _normalized_source_sets(capability, cutoff=None):
    result = {}
    if capability == "team_match_stats":
        queryset = _period_filter(
            ProviderMatchStatisticsObservation.objects.all(), cutoff,
        )
        for row in queryset.values(
            "provider__slug", "match_id", "stats", "conflicts",
        ).iterator(chunk_size=1000):
            if statistics_quality(row["stats"], conflicts=row["conflicts"])["is_usable"]:
                result.setdefault(row["provider__slug"], set()).add(row["match_id"])
        return result

    if capability == "lineups":
        queryset = _period_filter(ProviderMatchLineupObservation.objects.all(), cutoff)
        observations = {
            row["id"]: row
            for row in queryset.values("id", "provider__slug", "match_id").iterator(chunk_size=1000)
        }
        players = {}
        for row in ProviderLineupPlayerObservation.objects.filter(
            lineup_id__in=observations,
        ).values(
            "lineup_id", "side", "starter", "external_player_id", "player_name",
        ).iterator(chunk_size=2000):
            players.setdefault(row.pop("lineup_id"), []).append(row)
        for lineup_id, row in observations.items():
            if lineup_quality(players.get(lineup_id))["is_complete"]:
                result.setdefault(row["provider__slug"], set()).add(row["match_id"])
        return result

    if ProviderMatchEventObservation._meta.db_table not in connection.introspection.table_names():
        return result
    queryset = _period_filter(
        ProviderMatchEventObservation.objects.all(), cutoff,
    ).filter(~Q(event_type=""), ~Q(event_type="unknown"))
    for provider, match_id in queryset.values_list("provider__slug", "match_id").distinct():
        result.setdefault(provider, set()).add(match_id)
    return result


def _normalized_layer_counts(capability, usable, cutoff=None):
    model = {
        "team_match_stats": ProviderMatchStatisticsObservation,
        "lineups": ProviderMatchLineupObservation,
        "events": ProviderMatchEventObservation,
    }[capability]

    if model._meta.db_table not in connection.introspection.table_names():
        return {}

    queryset = _period_filter(model.objects.all(), cutoff)

    observed = {}
    for provider, match_id in queryset.values_list(
        "provider__slug", "match_id"
    ).distinct().iterator(chunk_size=2000):
        observed.setdefault(provider, set()).add(match_id)

    active = set(
        ProviderCapability.objects.filter(
            capability=capability,
            status=CapabilityStatus.ACTIVE,
        ).values_list("provider__slug", flat=True)
    )

    # Identity must match the exact normalized observation.
    links = ProviderMatchLink.objects.filter(
        provider_id=OuterRef("provider_id"),
        external_match_id=OuterRef("external_match_id"),
        match_id=OuterRef("match_id"),
        is_safe=True,
    )

    validated = (
        queryset.filter(
            snapshot__provider_id=F("provider_id"),
            snapshot__external_match_id=F("external_match_id"),
        )
        .exclude(external_match_id="")
        .annotate(
            _safe_link=Exists(links),
            _verified_link=Exists(links.filter(is_verified=True)),
        )
    )

    fields = [
        "id", "provider__slug", "match_id",
        "_safe_link", "_verified_link",
    ]
    if capability == "team_match_stats":
        fields += ["stats", "conflicts"]
    elif capability == "events":
        fields += ["event_type"]

    safe = {}
    verified = {}
    batch = []

    def consume(rows):
        players = {}

        if capability == "lineups":
            ids = [row["id"] for row in rows]
            for player in ProviderLineupPlayerObservation.objects.filter(
                lineup_id__in=ids
            ).values(
                "lineup_id", "side", "starter",
                "external_player_id", "player_name",
            ).iterator(chunk_size=2000):
                players.setdefault(player["lineup_id"], []).append(player)

        for row in rows:
            provider = row["provider__slug"]
            match_id = row["match_id"]

            if match_id not in usable.get(provider, set()):
                continue

            if capability == "team_match_stats":
                is_usable = statistics_quality(
                    row["stats"], conflicts=row["conflicts"]
                )["is_usable"]
            elif capability == "lineups":
                is_usable = lineup_quality(
                    players.get(row["id"])
                )["is_complete"]
            else:
                is_usable = events_are_usable([
                    {"event_type": row["event_type"]}
                ])

            if not is_usable:
                continue

            if row["_safe_link"]:
                safe.setdefault(provider, set()).add(match_id)
            if row["_verified_link"]:
                verified.setdefault(provider, set()).add(match_id)

    for row in validated.values(*fields).iterator(chunk_size=500):
        batch.append(row)
        if len(batch) == 500:
            consume(batch)
            batch.clear()

    if batch:
        consume(batch)

    layers = {}
    for provider in sorted(set(observed) | set(usable)):
        safe_ids = safe.get(provider, set())
        verified_ids = verified.get(provider, set())

        layers[provider] = {
            "observed": len(observed.get(provider, set())),
            "usable": len(usable.get(provider, set())),
            "safe": len(safe_ids),
            "verified": len(verified_ids),
            "production_admitted": (
                len(verified_ids) if provider in active else 0
            ),
        }

    return layers


def _api_observed(capability, cutoff=None):
    if capability == "team_match_stats":
        queryset = MatchStatistics.objects.filter(provider="api_football")
    else:
        queryset = RawMatchData.objects.filter(
            provider="api_football",
            data_type={
                "lineups": RawMatchData.DataType.LINEUPS,
                "events": RawMatchData.DataType.EVENT,
            }[capability],
        )
    if cutoff is not None:
        queryset = queryset.filter(match__start_timestamp__gte=cutoff)
    return queryset.values("match_id").distinct().count()


def build_quality_coverage_report(*, now=None):
    now = now or timezone.now()
    periods = {"all_history": None, "last_30_days": now - timedelta(days=30)}
    report = {
        "generated_at": now.isoformat(),
        "criteria": {
            "statistics": "at least 5 numeric home/away pairs; zero is valid",
            "lineups": "at least 11 unique starters for each side",
            "events": "at least one meaningful event and valid canonical match binding",
        },
        "periods": {},
    }
    all_api = {
        capability: _api_usable(capability)
        for capability in ("team_match_stats", "lineups", "events")
    }
    for period, cutoff in periods.items():
        section = {}
        for capability in ("team_match_stats", "lineups", "events"):
            api_ids = set(all_api[capability])
            if cutoff is not None:
                api_ids &= set(Match.objects.filter(
                    start_timestamp__gte=cutoff,
                ).values_list("id", flat=True))
            sources = _normalized_source_sets(capability, cutoff)
            layers = _normalized_layer_counts(capability, sources, cutoff)
            increments = {provider: ids - api_ids for provider, ids in sources.items()}
            union = set().union(*increments.values()) if increments else set()
            section[capability] = {
                "api_football_usable_distinct_matches": len(api_ids),
                "api_football": {
                    "observed": _api_observed(capability, cutoff),
                    "usable": len(api_ids),
                    "safe": len(api_ids),
                    "verified": len(api_ids),
                    "production_admitted": len(api_ids),
                },
                "coverage_layers_by_provider": layers,
                "normalized_usable_distinct_matches": {
                    provider: len(ids) for provider, ids in sorted(sources.items())
                },
                "incremental_beyond_api_football": {
                    "by_provider": {
                        provider: len(ids) for provider, ids in sorted(increments.items())
                    },
                    "deduplicated_union": len(union),
                    "cross_provider_duplicates_removed": sum(map(len, increments.values())) - len(union),
                },
            }
        report["periods"][period] = section
    return report
