from __future__ import annotations

from dataclasses import dataclass, field

from football.models import MatchStatistics, RawMatchData
from provider_data.models import ProviderMatchLink, ProviderRawSnapshot
from provider_data.normalizers.registry import get_normalizer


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
    incremental_matches: set[int] = field(default_factory=set)

    def as_dict(self):
        return {
            "provider": self.provider,
            "capability": self.capability,
            "normalizer_version": self.normalizer_version,
            "receipts": self.receipts,
            "parsed_receipts": self.parsed_receipts,
            "rejected_receipts": self.rejected_receipts,
            "safe_identity_receipts": self.safe_identity_receipts,
            "verified_identity_receipts": self.verified_identity_receipts,
            "canonical_matches": len(self.canonical_matches),
            "incremental_matches_beyond_api_football": len(self.incremental_matches),
        }


def _api_covered(capability, match_ids):
    if capability == "team_match_stats":
        return set(
            MatchStatistics.objects.filter(
                provider="api_football", match_id__in=match_ids,
            ).values_list("match_id", flat=True)
        )
    data_type = {
        "lineups": RawMatchData.DataType.LINEUPS,
        "events": RawMatchData.DataType.EVENT,
    }[capability]
    return set(
        RawMatchData.objects.filter(
            provider="api_football", data_type=data_type, match_id__in=match_ids,
        ).values_list("match_id", flat=True)
    )


def audit_replay_coverage(*, provider_slug, capability, chunk_size=100):
    version, normalizer = get_normalizer(provider_slug, capability)
    result = ReplayCoverage(provider_slug, capability, version)
    queryset = (
        ProviderRawSnapshot.objects.filter(
            provider__slug=provider_slug,
            capability=capability,
            semantic_status__in=["success", "partial"],
        ).order_by("pk").values("pk", "external_match_id", "payload")
    )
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
        parsed = []
        for row in rows:
            result.receipts += 1
            try:
                output = normalizer(row["payload"])
                useful = bool(
                    output.stats
                    or output.lineup.get("players")
                    or output.events
                )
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
            parsed.append(link.match_id)
        api_covered = _api_covered(capability, parsed)
        result.incremental_matches.update(set(parsed) - api_covered)

    for row in queryset.iterator(chunk_size=chunk_size):
        batch.append(row)
        if len(batch) >= chunk_size:
            consume(batch)
            batch.clear()
    if batch:
        consume(batch)
    return result
