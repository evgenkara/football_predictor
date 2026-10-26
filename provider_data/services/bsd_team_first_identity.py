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
from provider_data.archive_models import ProviderArchiveEntityObservation
from provider_data.models import Provider, ProviderEntityLink, ProviderMatchLink

RULE = "bsd_api_team_name_country_unique_v1"
YOUTH = re.compile(r"(?<!\w)(?:u[- ]?\d{2}|under[- ]?\d{2}|youth|junior|academy)(?!\w)", re.I)
WOMEN = re.compile(r"(?<!\w)(?:women|woman|female|ladies|femenin[ao]|frauen|жен|жіноч)(?!\w)", re.I)
RESERVE = re.compile(r"(?<!\w)(?:reserves?|reserve[- ]?team|b[- ]?team|ii|iii|2|b)(?!\w)", re.I)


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


def _country_facts(value):
    """Separate source-declared country ISO codes and explicit native names.

    Never infer a code from an untranslated country name or a team's name.
    Each comparison needs two claims in the *same* namespace.
    """
    codes, names = set(), set()
    if isinstance(value, dict):
        for key in ("country_code", "code", "iso", "iso2", "iso3"):
            code = country_code(value.get(key))
            if code:
                codes.add(code)
        for key in ("name", "country", "country_name"):
            c, n = _country_facts(value.get(key))
            codes.update(c)
            names.update(n)
        return codes, names
    if not isinstance(value, str):
        return codes, names
    value = value.strip()
    code = country_code(value)
    if code:
        codes.add(code)
    elif len(value) >= 4:
        name = exact_name(value)
        if len(name) >= 4:
            names.add(name)
    return codes, names


def _league_country(league):
    if league is None or not isinstance(league.evidence, dict):
        return set(), set()
    codes, names = set(), set()
    for key in ("country_code", "country", "country_name"):
        c, n = _country_facts(league.evidence.get(key))
        codes.update(c)
        names.update(n)
    return codes, names


def _official_api_teams(api_ids):
    """Use saved, exact API-Football /teams identities, not translated labels.

    Source-native player/team namespaces must never cross; a mismatched row
    cannot inject either a country or an alias into the mapping.
    """
    if not api_ids:
        return {}
    result = {}
    api = Provider.objects.filter(slug="api_football").first()
    if api is None:
        return result
    observations = (
        ProviderArchiveEntityObservation.objects.filter(
            provider=api, entity_type="team", receipt__endpoint="/teams",
            external_id__in=api_ids, receipt__http_status=200,
        ).only("external_id", "data").order_by("-pk")
    )
    for row in observations.iterator(chunk_size=500):
        if row.external_id in result:
            continue
        data = row.data if isinstance(row.data, dict) else {}
        native = data.get("team")
        if not isinstance(native, dict):
            continue
        pid = native.get("id")
        if (type(pid) is not int or pid <= 0
                or str(pid) != row.external_id):
            continue
        result[row.external_id] = {
            "name": native.get("name") if isinstance(native.get("name"), str) else "",
            "country": _country_facts(native.get("country")),
        }
    return result


def _country_comparison(source_facts, target_facts):
    proof, conflict = False, False
    for source, target in zip(source_facts, target_facts):
        if source and target:
            if source.intersection(target):
                proof = True
            else:
                conflict = True
    return proof, conflict


def category_conflict(source_team, source_league, target):
    """Do not silently turn a youth/women/reserve side into a senior male club."""
    source = f"{source_team} {source_league}"
    target_name = target.name
    gender = str(target.gender or "").strip().casefold()
    source_youth = bool(YOUTH.search(source))
    target_youth = bool(YOUTH.search(target_name))
    if source_youth != target_youth:
        return True
    # Reserve/B/II sides are distinct provider-native teams from the
    # corresponding senior club, even when both share country and crest.
    if bool(RESERVE.search(source_team)) != bool(RESERVE.search(target_name)):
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
    api_items = list(ExternalTeamId.objects.filter(
        provider="api_football",
    ).select_related("team").iterator(chunk_size=1000))
    official = _official_api_teams({str(item.external_id) for item in api_items})
    for item in api_items:
        native = official.get(str(item.external_id), {})
        for name in (item.team.name, native.get("name")):
            key = exact_name(name)
            if key:
                api_by_name[key][item.team_id] = (item.team, item.external_id)

    # Reciprocal uniqueness across the ENTIRE BSD catalog, including
    # differences between canonical and API-native names for one target.
    reverse_names = defaultdict(set)
    for name, native_ids in source_names.items():
        matches = api_by_name.get(name, {})
        if len(matches) == 1:
            canonical_id = next(iter(matches))
            reverse_names[canonical_id].update(native_ids)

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
    stats["api_native_ids"] = len(api_items)
    stats["api_native_team_details"] = len(official)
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
        if reverse_names.get(team_id) != {source.external_id}:
            stats["duplicate_target_mapping"] += 1
            continue
        league = tournaments.get(source.parent_external_id)
        source_country = _league_country(league)
        if source_country[0] or source_country[1]:
            stats["bsd_country_evidence_on_exact_name"] += 1
        target_country = _country_facts(target.country_code)
        native = official.get(str(api_id), {})
        native_country = native.get("country", (set(), set()))
        target_country = tuple(
            target_country[i] | native_country[i] for i in (0, 1)
        )
        country_proof, country_conflict = _country_comparison(
            source_country, target_country,
        )
        if country_proof:
            stats["verified_country_agreement"] += 1
        verified_league = _verified_tournament(
            source, tournaments, league_ct.pk,
        )
        # Any independent country contradiction excludes the candidate.
        if country_conflict:
            stats["country_conflict"] += 1
            continue
        league_name = league.external_name if league else ""
        if category_conflict(source.external_name, league_name, target):
            stats["team_category_conflict"] += 1
            continue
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
            "country": (
                sorted(source_country[0] & target_country[0])[0]
                if source_country[0] & target_country[0] else
                sorted(source_country[1] & target_country[1])[0]
                if source_country[1] & target_country[1] else ""
            ),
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
    official = _official_api_teams({
        str(item["api_football_team_id"]) for item in candidates
    })
    # One preflight for the entire command page: re-evaluate native aliases,
    # duplicate normalized names and reciprocal uniqueness before any write.
    # Candidate rows originate in a maximum 5000-row catalog page.
    fresh = {}
    if candidates:
        _, current = team_first_candidates(
            after_id=min(x["bsd_link_id"] for x in candidates) - 1,
            limit=5000,
        )
        fresh = {x["bsd_link_id"]: x for x in current}
    for item in candidates:
        if fresh.get(item["bsd_link_id"]) != item:
            result["evidence_changed"] += 1
            continue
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
                    or exact_name(row.external_name) not in {
                        exact_name(target.name),
                        exact_name(official.get(
                            str(item["api_football_team_id"]), {}
                        ).get("name")),
                    }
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
            src_country = _league_country(league)
            dst_country = _country_facts(target.country_code)
            native_country = official.get(
                str(item["api_football_team_id"]), {}
            ).get("country", (set(), set()))
            dst_country = tuple(
                dst_country[i] | native_country[i] for i in (0, 1)
            )
            country_proof, country_conflict = _country_comparison(
                src_country, dst_country,
            )
            if (country_conflict or category_conflict(
                        row.external_name,
                        league.external_name if league else "",
                        target,
                    )):
                result["evidence_changed"] += 1
                continue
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
