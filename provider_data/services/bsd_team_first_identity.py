"""Conservative BSD -> API-Football team-first identity, without provider HTTP.

BSD native club IDs come from its stored catalog. API-Football native IDs
come from existing ExternalTeamId records. Matching names is *candidate
discovery*, never sufficient proof: two independent source-backed constraints
are required (reciprocal uniqueness and country or verified tournament).
No fixture identity is required to bootstrap team identity.
"""
from __future__ import annotations

import re
import unicodedata
from collections import Counter, defaultdict

from django.contrib.contenttypes.models import ContentType
from django.db import transaction
from django.db.models import Q

from football.models import ExternalTeamId, Match, Team, Tournament
from provider_data.models import Provider, ProviderEntityLink, ProviderMatchLink

RULE = "bsd_api_team_name_country_unique_v1"
YOUTH = re.compile(r"(?<!\w)(?:u[- ]?\d{2}|under[- ]?\d{2}|youth|junior|academy)(?!\w)", re.I)
WOMEN = re.compile(r"(?<!\w)(?:women|woman|female|ladies|femenin[ao]|frauen|жен|жіноч)(?!\w)", re.I)


def exact_name(value):
    """Fold case, accents and punctuation, NOT identity-bearing team tokens."""
    if not isinstance(value, str):
        return ""
    value = unicodedata.normalize("NFKD", value).casefold()
    value = "".join(c for c in value if not unicodedata.combining(c))
    return "".join(c for c in value if c.isalnum())


def country_code(value):
    value = str(value or "").strip().upper()
    return value if re.fullmatch(r"[A-Z]{2,3}", value) else ""


def category_conflict(source_team, source_league, target):
    """Do not silently turn a youth/women/reserve side into a senior male club."""
    source = f"{source_team} {source_league}"
    target_name = target.name
    gender = str(target.gender or "").strip().casefold()
    source_youth = bool(YOUTH.search(source))
    target_youth = bool(YOUTH.search(target_name))
    if source_youth != target_youth:
        return True
    source_women = bool(WOMEN.search(source))
    target_women = bool(WOMEN.search(target_name)) or gender in (
        "female", "women", "woman", "f", "w",
    )
    return source_women != target_women


def _verified_tournament(row, tournament_links, ct_id):
    if not row.parent_external_id:
        return None
    link = tournament_links.get(row.parent_external_id)
    if (link is None or not link.is_verified or link.decision != "accepted"
            or link.canonical_content_type_id != ct_id
            or not link.canonical_object_id):
        return None
    return link.canonical_object_id


def team_first_candidates(*, after_id=0, limit=2000):
    """Return bounded candidates and reason counts; DB stays unchanged.

    The global reverse-uniqueness check uses the full BSD team catalog, not
    merely the current page. Only native source IDs from the two providers
    may be compared. No fuzzy guesses, external API calls or new SQL tables.
    """
    if type(after_id) is not int or after_id < 0:
        raise ValueError("after_id must be >= 0")
    if type(limit) is not int or not 1 <= limit <= 5000:
        raise ValueError("limit must be 1..5000")

    bsd = Provider.objects.get(slug="bsd_football")
    team_ct = ContentType.objects.get_for_model(Team)
    league_ct = ContentType.objects.get_for_model(Tournament)

    # A BSD team ID can have only one verified canonical owner. Detect
    # duplicates over the ENTIRE source catalog, not a single cursor page.
    source_names = defaultdict(set)
    for eid, name in ProviderEntityLink.objects.filter(
        provider=bsd, entity_type="team",
    ).values_list("external_id", "external_name").iterator(chunk_size=1000):
        key = exact_name(name)
        if key:
            source_names[key].add(eid)

    api_by_name = defaultdict(dict)
    for item in ExternalTeamId.objects.filter(
        provider="api_football",
    ).select_related("team").iterator(chunk_size=1000):
        name = exact_name(item.team.name)
        if name:
            api_by_name[name][item.team_id] = (item.team, item.external_id)

    tournaments = {
        row.external_id: row
        for row in ProviderEntityLink.objects.filter(
            provider=bsd, entity_type="tournament",
        ).only(
            "external_id", "external_name", "evidence", "is_verified",
            "decision", "canonical_content_type_id", "canonical_object_id",
        ).iterator(chunk_size=1000)
    }

    # Existing trusted fixture identities are negative evidence when they
    # contradict a proposed team link; they are not used to pick candidates.
    trusted_targets = defaultdict(set)
    trusted = ProviderMatchLink.objects.filter(
        provider=bsd, is_safe=True, is_verified=True,
    ).values_list(
        "external_home_team_id", "match__home_team_id",
        "external_away_team_id", "match__away_team_id",
    )
    for home_id, home_pk, away_id, away_pk in trusted.iterator(chunk_size=1000):
        if home_id and home_pk:
            trusted_targets[str(home_id)].add(home_pk)
        if away_id and away_pk:
            trusted_targets[str(away_id)].add(away_pk)

    stats = Counter()
    rows = ProviderEntityLink.objects.filter(
        provider=bsd, entity_type="team", pk__gt=after_id,
    ).order_by("pk")[:limit]
    candidates = []
    last_id = after_id
    for source in rows.iterator(chunk_size=200):
        stats["scanned"] += 1
        last_id = source.pk
        key = exact_name(source.external_name)
        if len(key) < 4:
            stats["short_or_unknown_name"] += 1
            continue
        if source.decision in ("rejected", "ambiguous"):
            stats["manual_or_ambiguous_block"] += 1
            continue
        if len(source_names[key]) != 1:
            stats["duplicate_bsd_name"] += 1
            continue
        possible = api_by_name.get(key, {})
        if not possible:
            stats["no_exact_api_name"] += 1
            continue
        if len(possible) != 1:
            stats["ambiguous_api_name"] += 1
            continue
        team_id, (target, api_id) = next(iter(possible.items()))
        league = tournaments.get(source.parent_external_id)
        source_country = country_code(
            (league.evidence or {}).get("country_code")
            if league and isinstance(league.evidence, dict) else "",
        )
        target_country = country_code(target.country_code)
        verified_league = _verified_tournament(
            source, tournaments, league_ct.pk,
        )
        # If country claims are present but disagree, league mapping must
        # NOT override a conflicting national identity.
        if source_country and target_country and source_country != target_country:
            stats["country_conflict"] += 1
            continue
        league_name = league.external_name if league else ""
        if category_conflict(source.external_name, league_name, target):
            stats["team_category_conflict"] += 1
            continue
        country_proof = bool(
            source_country and target_country and source_country == target_country,
        )
        tournament_proof = False
        if verified_league:
            tournament_proof = Match.objects.filter(
                tournament_id=verified_league,
            ).filter(Q(home_team_id=team_id) | Q(away_team_id=team_id)).exists()
        if not (country_proof or tournament_proof):
            stats["insufficient_country_or_league_proof"] += 1
            continue
        evidence_targets = trusted_targets.get(source.external_id, set())
        if evidence_targets and evidence_targets != {team_id}:
            stats["verified_fixture_conflict"] += 1
            continue
        if (source.canonical_object_id is not None and (
                source.canonical_content_type_id != team_ct.pk
                or source.canonical_object_id != team_id)):
            stats["existing_identity_conflict"] += 1
            continue
        # An independent BSD ID cannot own a second verified canonical club.
        reverse = ProviderEntityLink.objects.filter(
            provider=bsd, entity_type="team", is_verified=True,
            decision="accepted", canonical_content_type=team_ct,
            canonical_object_id=team_id,
        ).exclude(pk=source.pk)
        if reverse.exists():
            stats["reverse_identity_conflict"] += 1
            continue
        if source.is_verified:
            if (source.decision == "accepted"
                    and source.canonical_content_type_id == team_ct.pk
                    and source.canonical_object_id == team_id):
                stats["already_verified"] += 1
            else:
                stats["existing_identity_conflict"] += 1
            continue
        stats["ready"] += 1
        candidates.append({
            "bsd_link_id": source.pk,
            "bsd_team_id": source.external_id,
            "bsd_name": source.external_name,
            "canonical_team_id": team_id,
            "api_football_team_id": str(api_id),
            "country": source_country if country_proof else "",
            "bsd_tournament_id": source.parent_external_id,
            "canonical_tournament_id": verified_league if tournament_proof else None,
        })
    stats["next_after_id"] = last_id
    stats["http"] = 0
    return dict(stats), candidates


def apply_team_first(candidates):
    """Only update already existing BSD team entity links; revalidate locks."""
    bsd = Provider.objects.get(slug="bsd_football")
    team_ct = ContentType.objects.get_for_model(Team)
    result = Counter()
    for item in candidates:
        with transaction.atomic():
            # Serialize our own workers and guard against concurrent
            # name/country catalog changes. Never create new team identities.
            Provider.objects.select_for_update().get(pk=bsd.pk)
            row = ProviderEntityLink.objects.select_for_update().get(
                pk=item["bsd_link_id"], provider=bsd, entity_type="team",
                external_id=item["bsd_team_id"],
            )
            target = Team.objects.get(pk=item["canonical_team_id"])
            if (row.is_verified or row.decision in ("rejected", "ambiguous")
                    or exact_name(row.external_name) != exact_name(
                    item["bsd_name"])
                    or (row.canonical_object_id is not None and (
                        row.canonical_content_type_id != team_ct.pk
                        or row.canonical_object_id != target.pk))):
                result["stale_or_conflicted"] += 1
                continue
            api = ExternalTeamId.objects.filter(
                provider="api_football", team_id=target.pk,
                external_id=item["api_football_team_id"],
            ).exists()
            if not api:
                result["lost_api_anchor"] += 1
                continue
            if ProviderEntityLink.objects.filter(
                provider=bsd, entity_type="team", decision="accepted",
                is_verified=True, canonical_content_type=team_ct,
                canonical_object_id=target.pk,
            ).exclude(pk=row.pk).exists():
                result["reverse_conflict"] += 1
                continue
            # Recheck the specific proof, without rebuilding the entire
            # BSD and API catalog for EACH club (which is quadratic).
            # Exact same-name duplicates and opposing fixture assignments
            # remain fail-closed on concurrent catalog updates.
            if row.parent_external_id != item["bsd_tournament_id"]:
                result["evidence_changed"] += 1
                continue
            if ProviderEntityLink.objects.filter(
                provider=bsd, entity_type="team",
                external_name__iexact=row.external_name,
            ).exclude(pk=row.pk).exists():
                result["duplicate_bsd_name"] += 1
                continue
            if ExternalTeamId.objects.filter(
                provider="api_football", team__name__iexact=target.name,
            ).exclude(team_id=target.pk).exists():
                result["ambiguous_api_name"] += 1
                continue
            league = ProviderEntityLink.objects.filter(
                provider=bsd, entity_type="tournament",
                external_id=row.parent_external_id,
            ).first() if row.parent_external_id else None
            src_country = country_code(
                (league.evidence or {}).get("country_code")
                if league and isinstance(league.evidence, dict) else "",
            )
            dst_country = country_code(target.country_code)
            if ((src_country and dst_country and src_country != dst_country)
                    or category_conflict(
                        row.external_name,
                        league.external_name if league else "",
                        target,
                    )):
                result["evidence_changed"] += 1
                continue
            country_proof = bool(src_country and dst_country
                                 and src_country == dst_country)
            tournament_id = None
            if (league and league.is_verified and league.decision == "accepted"
                    and league.canonical_content_type ==
                    ContentType.objects.get_for_model(Tournament)):
                tournament_id = league.canonical_object_id
            tournament_proof = bool(
                tournament_id and Match.objects.filter(
                    tournament_id=tournament_id,
                ).filter(
                    Q(home_team_id=target.pk) | Q(away_team_id=target.pk)
                ).exists()
            )
            if not (country_proof or tournament_proof):
                result["lost_country_or_league_proof"] += 1
                continue
            fixture_targets = ProviderMatchLink.objects.filter(
                provider=bsd, is_safe=True, is_verified=True,
            ).filter(
                Q(external_home_team_id=row.external_id) |
                Q(external_away_team_id=row.external_id)
            ).values_list(
                "external_home_team_id", "match__home_team_id",
                "external_away_team_id", "match__away_team_id",
            )
            if any(
                (h == row.external_id and ht != target.pk) or
                (a == row.external_id and at != target.pk)
                for h, ht, a, at in fixture_targets
            ):
                result["verified_fixture_conflict"] += 1
                continue
            row.canonical_content_type = team_ct
            row.canonical_object_id = target.pk
            row.decision = "accepted"
            row.resolution_method = "exact"
            row.is_verified = True
            row.confidence = 1.0
            row.evidence = {
                **(row.evidence if isinstance(row.evidence, dict) else {}),
                "verified_rule": RULE,
                "api_football_team_id": item["api_football_team_id"],
                "country": item["country"],
                "bsd_tournament_id": item["bsd_tournament_id"],
                "canonical_tournament_id": item["canonical_tournament_id"],
            }
            row.save(update_fields=(
                "canonical_content_type", "canonical_object_id",
                "decision", "resolution_method", "is_verified",
                "confidence", "evidence", "updated_at",
            ))
            result["linked"] += 1
    result["http"] = 0
    return dict(result)
