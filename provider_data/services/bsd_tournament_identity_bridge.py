"""Offline BSD league -> API-Football tournament identity from verified fixtures.

Canonical ID is the existing football.Tournament ID; no parallel registry
tables or cross-provider ID guesses. Two INDEPENDENT already-verified fixtures
with different oriented club pairs are required to seed one BSD league ID.
The API-Football tournament ID must already exist. Fail closed on both-way
collisions and source-declared country-code conflicts. No provider HTTP.
"""
from __future__ import annotations

from collections import Counter, defaultdict

from django.contrib.contenttypes.models import ContentType
from django.db import transaction

from football.models import ExternalTournamentId, Tournament
from provider_data.models import Provider, ProviderEntityLink, ProviderMatchLink

RULE = "bsd_verified_fixtures_to_api_tournament_v1"


def _code(value):
    import re
    v = str(value or "").strip().upper()
    return v if re.fullmatch(r"[A-Z]{2,3}", v) else ""


def _bsd_country_code(link):
    evidence = link.evidence if isinstance(link.evidence, dict) else {}
    code = _code(evidence.get("country_code"))
    if code:
        return code
    country = evidence.get("country")
    if isinstance(country, dict):
        return _code(country.get("code") or country.get("country_code"))
    return ""


def tournament_candidates(*, after_id=0, limit=1000):
    if type(after_id) is not int or after_id < 0:
        raise ValueError("after_id must be >= 0")
    if type(limit) is not int or not 1 <= limit <= 5000:
        raise ValueError("limit must be in 1..5000")
    bsd = Provider.objects.get(slug="bsd_football")
    ct = ContentType.objects.get_for_model(Tournament)
    page = list(ProviderEntityLink.objects.filter(
        provider=bsd, entity_type="tournament", pk__gt=after_id,
    ).order_by("pk")[:limit])
    out = Counter()
    out["scanned"] = len(page)
    out["next_after_id"] = page[-1].pk if page else after_id
    out["http"] = 0
    if not page:
        return dict(out), []
    ext_ids = [row.external_id for row in page]
    fixtures = defaultdict(lambda: defaultdict(set))
    for ext_id, match_id, target_id, home_id, away_id in (
        ProviderMatchLink.objects.filter(
            provider=bsd, is_safe=True, is_verified=True,
            external_tournament_id__in=ext_ids,
        ).values_list(
            "external_tournament_id", "match_id", "match__tournament_id",
            "match__home_team_id", "match__away_team_id",
        ).iterator(chunk_size=1000)
    ):
        if ext_id and target_id and home_id and away_id:
            fixtures[str(ext_id)][target_id].add(
                (match_id, home_id, away_id)
            )

    api_ids = dict(ExternalTournamentId.objects.filter(
        provider="api_football",
    ).values_list("tournament_id", "external_id"))
    canonical_ids = {
        target_id for assignments in fixtures.values()
        for target_id in assignments
    }
    targets = Tournament.objects.in_bulk(canonical_ids)
    # Inverse injectivity across all existing VERIFIED BSD tournament claims,
    # never only within one page.
    reverse = defaultdict(set)
    for sid, tid in ProviderEntityLink.objects.filter(
        provider=bsd, entity_type="tournament", is_verified=True,
        decision="accepted", canonical_content_type=ct,
        canonical_object_id__isnull=False,
    ).values_list("external_id", "canonical_object_id").iterator(
        chunk_size=1000
    ):
        reverse[tid].add(sid)
    new_claims = defaultdict(set)
    prepared = []
    for source in page:
        sid = source.external_id
        if source.decision in ("rejected", "ambiguous"):
            out["manual_block"] += 1
            continue
        assignments = fixtures.get(sid, {})
        if not assignments:
            out["no_verified_fixture_proof"] += 1
            continue
        if len(assignments) != 1:
            out["conflicting_verified_fixture_tournaments"] += 1
            continue
        tid, supports = next(iter(assignments.items()))
        # Distinct fixture IDs AND different oriented pairs prevent one
        # repeated / replayed fixture from claiming an entire league.
        distinct_matches = {x[0] for x in supports}
        distinct_pairs = {(x[1], x[2]) for x in supports}
        if len(distinct_matches) < 2 or len(distinct_pairs) < 2:
            out["insufficient_independent_fixtures"] += 1
            continue
        target = targets.get(tid)
        if target is None or not api_ids.get(tid):
            out["missing_api_tournament_anchor"] += 1
            continue
        src_country = _bsd_country_code(source)
        dst_country = _code(target.country_code)
        if src_country and dst_country and src_country != dst_country:
            out["country_conflict"] += 1
            continue
        if (source.canonical_object_id is not None and (
                source.canonical_content_type_id != ct.pk or
                source.canonical_object_id != tid)):
            out["existing_canonical_conflict"] += 1
            continue
        owners = reverse.get(tid, set())
        if owners and owners != {sid}:
            out["reverse_verified_conflict"] += 1
            continue
        if source.is_verified:
            if (source.decision == "accepted"
                    and source.canonical_content_type_id == ct.pk
                    and source.canonical_object_id == tid):
                out["already_verified"] += 1
            else:
                out["verified_claim_conflict"] += 1
            continue
        new_claims[tid].add(sid)
        prepared.append({
            "link_id": source.pk,
            "bsd_tournament_id": sid,
            "canonical_tournament_id": tid,
            "api_tournament_id": str(api_ids[tid]),
            "match_ids": sorted(distinct_matches)[:8],
            "match_count": len(distinct_matches),
            "country_code": src_country if src_country == dst_country else "",
        })
    candidates = []
    for p in prepared:
        if len(new_claims[p["canonical_tournament_id"]]) != 1:
            out["reverse_candidate_collision"] += 1
        else:
            candidates.append(p)
    out["ready"] = len(candidates)
    return dict(out), candidates


def apply_tournament_candidates(candidates):
    """Re-evaluate under lock without writing matches, teams, or RAW."""
    if not candidates:
        return {"linked": 0, "http": 0}
    bsd = Provider.objects.get(slug="bsd_football")
    ct = ContentType.objects.get_for_model(Tournament)
    out = Counter()
    # One batched source re-evaluation avoids expensive full scans per row.
    after = min(p["link_id"] for p in candidates) - 1
    expected = {}
    seen = 0
    while seen < len(candidates) + 5000:
        counts, page = tournament_candidates(
            after_id=after, limit=5000,
        )
        expected.update({p["link_id"]: p for p in page})
        scanned = counts.get("scanned", 0)
        seen += scanned
        if not scanned or counts["next_after_id"] == after:
            break
        after = counts["next_after_id"]
        if after >= max(p["link_id"] for p in candidates):
            break
    for item in candidates:
        if expected.get(item["link_id"]) != item:
            out["stale_proposal"] += 1
            continue
        with transaction.atomic():
            Provider.objects.select_for_update().get(pk=bsd.pk)
            row = ProviderEntityLink.objects.select_for_update().get(
                pk=item["link_id"], provider=bsd, entity_type="tournament",
                external_id=item["bsd_tournament_id"],
            )
            if (row.is_verified or row.decision in ("rejected", "ambiguous")
                    or (row.canonical_object_id is not None and (
                        row.canonical_content_type_id != ct.pk or
                        row.canonical_object_id != item["canonical_tournament_id"]))):
                out["changed_or_conflicted"] += 1
                continue
            if not ExternalTournamentId.objects.filter(
                provider="api_football",
                tournament_id=item["canonical_tournament_id"],
                external_id=item["api_tournament_id"],
            ).exists():
                out["lost_api_anchor"] += 1
                continue
            if ProviderEntityLink.objects.filter(
                provider=bsd, entity_type="tournament",
                canonical_content_type=ct,
                canonical_object_id=item["canonical_tournament_id"],
                decision="accepted", is_verified=True,
            ).exclude(pk=row.pk).exists():
                out["reverse_conflict"] += 1
                continue
            src_country = _bsd_country_code(row)
            target = Tournament.objects.get(pk=item["canonical_tournament_id"])
            dst_country = _code(target.country_code)
            if src_country and dst_country and src_country != dst_country:
                out["country_changed"] += 1
                continue
            proofs = list(ProviderMatchLink.objects.filter(
                provider=bsd, is_safe=True, is_verified=True,
                external_tournament_id=row.external_id,
            ).values_list(
                "match_id", "match__tournament_id",
                "match__home_team_id", "match__away_team_id",
            ))
            if (len({p[1] for p in proofs}) != 1
                    or {p[1] for p in proofs} != {
                        item["canonical_tournament_id"]}
                    or len({p[0] for p in proofs}) < 2
                    or len({(p[2], p[3]) for p in proofs}) < 2):
                out["fixture_proof_changed"] += 1
                continue
            row.canonical_content_type = ct
            row.canonical_object_id = item["canonical_tournament_id"]
            row.decision = "accepted"
            row.resolution_method = "provider_id"
            row.confidence = 1.0
            row.is_verified = True
            row.evidence = {
                **(row.evidence if isinstance(row.evidence, dict) else {}),
                "verified_rule": RULE,
                "api_football_tournament_id": item["api_tournament_id"],
                "supporting_match_ids": item["match_ids"],
                "distinct_matches": item["match_count"],
            }
            row.save(update_fields=[
                "canonical_content_type", "canonical_object_id",
                "decision", "resolution_method", "confidence",
                "is_verified", "evidence", "updated_at",
            ])
            out["linked"] += 1
    out["http"] = 0
    return dict(out)
