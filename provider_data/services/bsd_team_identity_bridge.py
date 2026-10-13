"""Proof-based, zero-HTTP BSD team identity recovery from verified fixtures.

Only exact native home/away IDs from two independent strictly verified
canonical matches can confirm a club. No fuzzy names, no guess from 1 fixture,
no overwriting existing conflicting identity claims.
"""
from __future__ import annotations

from collections import defaultdict, Counter

from django.contrib.contenttypes.models import ContentType
from django.db import transaction
from django.db.models import Q

from football.models import Team
from provider_data.models import ProviderEntityLink, ProviderMatchLink, ProviderRawSnapshot
from provider_data.services.bsd_identity import strict_bsd_identity

RULE = "bsd_two_strict_verified_fixtures_v1"


def recover_saved_squad_identities(*, apply=False, max_snapshots=200):
    if not 1 <= max_snapshots <= 1000:
        raise ValueError("max_snapshots must be 1..1000")

    snaps = ProviderRawSnapshot.objects.filter(
        provider__slug="bsd_football",
        semantic_status="success",
        collector_version="bsd_auxiliary_roster_form_v1",
        request_key__startswith="bsd:aux:squad:",
    ).order_by("-fetched_at", "-pk").values_list(
        "provider_id", "external_team_id"
    )[:max_snapshots]

    ids_by_provider = defaultdict(set)
    for provider_id, native_id in snaps:
        if str(native_id or "").isdigit() and int(native_id) > 0:
            ids_by_provider[provider_id].add(str(native_id))

    counts = Counter()
    counts["candidate_native_teams"] = sum(map(len, ids_by_provider.values()))

    ct = ContentType.objects.get_for_model(Team)
    for provider_id, native_ids in ids_by_provider.items():
        evidence = defaultdict(lambda: defaultdict(set))
        links = ProviderMatchLink.objects.filter(
            provider_id=provider_id, is_safe=True, is_verified=True
        ).filter(
            Q(external_home_team_id__in=native_ids) |
            Q(external_away_team_id__in=native_ids)
        ).select_related("match", "match__home_team", "match__away_team")

        for link in links.iterator(chunk_size=300):
            # Source home/away names and kickoff must independently agree,
            # even if a legacy identity process marked this fixture verified.
            if not strict_bsd_identity(link):
                counts["match_proof_rejected"] += 1
                continue
            for native_id, team_id in (
                (link.external_home_team_id, link.match.home_team_id),
                (link.external_away_team_id, link.match.away_team_id),
            ):
                if native_id in native_ids:
                    evidence[native_id][team_id].add(link.match_id)

        for native_id in sorted(native_ids):
            assignments = evidence.get(native_id, {})
            total_matches = sum(len(v) for v in assignments.values())
            if len(assignments) != 1:
                counts["no_unique_identity"] += 1
                continue
            team_id, fixture_ids = next(iter(assignments.items()))
            if len(fixture_ids) < 2:
                counts["insufficient_proof"] += 1
                continue
            existing = ProviderEntityLink.objects.filter(
                provider_id=provider_id,entity_type="team",external_id=native_id,
            ).first()
            if existing is not None:
                if existing.is_verified:
                    if (existing.canonical_content_type_id == ct.pk
                            and existing.canonical_object_id == team_id):
                        counts["already_verified"] += 1
                    else:
                        counts["identity_conflict"] += 1
                    continue
                if (existing.canonical_object_id is not None
                        and (existing.canonical_content_type_id != ct.pk
                             or existing.canonical_object_id != team_id)):
                    counts["identity_conflict"] += 1
                    continue
            other = ProviderEntityLink.objects.filter(
                provider_id=provider_id,entity_type="team",
                canonical_content_type=ct,canonical_object_id=team_id,
                is_verified=True,
            ).exclude(external_id=native_id)
            if other.exists():
                counts["reverse_conflict"] += 1
                continue
            counts["ready"] += 1
            if not apply:
                continue
            # Row locking protects against concurrent collector/linker writes.
            with transaction.atomic():
                provider = ProviderRawSnapshot.objects.select_related("provider").filter(
                    provider_id=provider_id,
                    external_team_id=native_id,
                ).values_list("provider_id",flat=True).first()
                if provider is None:
                    continue
                target, created = ProviderEntityLink.objects.select_for_update().get_or_create(
                    provider_id=provider_id,
                    entity_type="team",
                    external_id=native_id,
                )
                if target.is_verified:
                    continue
                if target.canonical_object_id is not None and (
                    target.canonical_content_type_id != ct.pk
                    or target.canonical_object_id != team_id
                ):
                    counts["identity_conflict"] += 1
                    continue
                if ProviderEntityLink.objects.filter(
                    provider_id=provider_id,entity_type="team",
                    canonical_content_type=ct, canonical_object_id=team_id,
                    is_verified=True,
                ).exclude(external_id=native_id).exists():
                    counts["reverse_conflict"] += 1
                    continue
                target.canonical_content_type=ct
                target.canonical_object_id=team_id
                target.decision="accepted"
                target.resolution_method="exact"
                target.is_verified=True
                target.confidence=1.0
                target.evidence={
                    **(target.evidence or {}),
                    "verified_rule":RULE,
                    "fixture_ids": sorted(fixture_ids)[:8],
                    "distinct_match_count":len(fixture_ids),
                }
                target.save()
                counts["linked"] += 1
    counts["http"] = 0
    return dict(counts)
