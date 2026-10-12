"""Promote only independently repeatable exact Promiedos fixture identity.

No HTTP, no fuzzy matching and no new provider IDs. Two separate successful
fixture board observations must agree on all source IDs, teams, league and
kickoff. The match must also be unique in its canonical competition.
"""
from collections import defaultdict
from dataclasses import dataclass
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from football.models import Match
from provider_data.adapters.promiedos import (
    iter_games, normalize_name, parse_kickoff, team_data,
)
from provider_data.models import (
    Provider, ProviderMatchLink, ProviderRawSnapshot, ResolutionMethod,
)

VERIFICATION_VERSION = "promiedos_live_exact_repeat_v1"
ALLOWED_METHODS = frozenset((ResolutionMethod.EXACT, ResolutionMethod.PROVIDER_ID))
REQUIRED_OBSERVATIONS = 2
MIN_OBSERVATION_SEPARATION_SECONDS = 60


@dataclass(frozen=True)
class IdentityDecision:
    link_id: int
    match_id: int
    external_id: str
    status: str
    snapshot_ids: tuple[int, ...] = ()


def _source_fingerprints(payload):
    """Do not trust fixture IDs repeated within a single response."""
    result, duplicates = {}, set()
    for league, game in iter_games(payload):
        external_id = str(game.get("id") or "")
        home, away = team_data(game, "home"), team_data(game, "away")
        try:
            kickoff = parse_kickoff(game.get("start_time"))
        except (TypeError, ValueError):
            kickoff = None
        if not external_id or kickoff is None:
            continue
        identity = (
            str(home.get("id") or ""),
            str(away.get("id") or ""),
            str(league.get("id") or ""),
            kickoff,
            normalize_name(home.get("name") or home.get("short_name")),
            normalize_name(away.get("name") or away.get("short_name")),
            normalize_name(league.get("name")),
        )
        if external_id in result:
            duplicates.add(external_id)
        result[external_id] = identity
    for external_id in duplicates:
        result.pop(external_id, None)
    return result


def _identity_matches(link, identity):
    if len(identity) != 7:
        return False
    h_id, a_id, league_id, kickoff, home, away, league = identity
    match = link.match
    if not all((h_id, a_id, league_id, home, away, league)):
        return False
    if (
        h_id != link.external_home_team_id
        or a_id != link.external_away_team_id
        or league_id != link.external_tournament_id
        or link.source_kickoff is None
    ):
        return False
    if (
        abs((kickoff - match.start_timestamp).total_seconds()) > 120
        or abs((kickoff - link.source_kickoff).total_seconds()) > 60
        or home != normalize_name(match.home_team.name)
        or away != normalize_name(match.away_team.name)
        or league != normalize_name(match.tournament.name)
        or home == away
    ):
        return False
    return True


def _match_unique(link):
    match = link.match
    return (
        Match.objects.filter(
            tournament_id=match.tournament_id,
            home_team_id=match.home_team_id,
            away_team_id=match.away_team_id,
            start_timestamp__gte=match.start_timestamp - timedelta(minutes=5),
            start_timestamp__lte=match.start_timestamp + timedelta(minutes=5),
        ).count() == 1
        and not ProviderMatchLink.objects.filter(
            provider_id=link.provider_id,
            match_id=match.pk,
        ).exclude(pk=link.pk).exists()
    )


def _two_matching_observations(link, observations):
    ordered = sorted(
        observations, key=lambda row: (row[1], row[0]), reverse=True,
    )
    if len(ordered) < REQUIRED_OBSERVATIONS:
        return ()
    newest = ordered[0]
    if not _identity_matches(link, newest[2]):
        return ()
    for older in ordered[1:]:
        # Never skip a contradictory intermediate observation to cherry-pick
        # two earlier agreeing records from a drifting provider feed.
        if older[2] != newest[2] or not _identity_matches(link, older[2]):
            return ()
        if (newest[1] - older[1]).total_seconds() >= MIN_OBSERVATION_SEPARATION_SECONDS:
            return (newest[0], older[0])
    return ()


def evaluate_promiedos_identity(now=None):
    """Read-only candidate evaluation for upcoming / currently LIVE games."""
    now = now or timezone.now()
    provider = Provider.objects.filter(slug="promiedos", is_enabled=True).first()
    if provider is None:
        return []
    links = list(
        ProviderMatchLink.objects.filter(
            provider=provider,
            is_safe=True,
            is_verified=False,
            match__start_timestamp__gte=now - timedelta(hours=5),
            match__start_timestamp__lte=now + timedelta(hours=30),
        ).select_related(
            "provider", "match", "match__home_team",
            "match__away_team", "match__tournament",
        ).order_by("pk")
    )
    if not links:
        return []

    by_external = defaultdict(list)
    # At most 32 full-board snapshots; 2 observations separated by one minute.
    recent = ProviderRawSnapshot.objects.filter(
        provider=provider,
        capability="fixtures",
        semantic_status="success",
        request_key__startswith="games:",
        fetched_at__gte=now - timedelta(hours=36),
        fetched_at__lte=now,
    ).order_by("-fetched_at", "-pk")[:32]
    target_ids = {link.external_match_id for link in links}
    for snapshot in recent:
        for external_id, fingerprint in _source_fingerprints(snapshot.payload).items():
            if external_id in target_ids:
                by_external[external_id].append(
                    (snapshot.pk, snapshot.fetched_at, fingerprint)
                )

    decisions = []
    for link in links:
        if link.resolution_method not in ALLOWED_METHODS:
            status = "NOT_EXACT"
        elif not _match_unique(link):
            status = "AMBIGUOUS_MATCH"
        else:
            observations = by_external.get(link.external_match_id, ())
            # A later mismatching response invalidates earlier evidence.
            # Never approve identities using cherry-picked old snapshots.
            latest = max(
                observations, key=lambda item: (item[1], item[0]),
                default=None,
            )
            if latest is not None and not _identity_matches(link, latest[2]):
                decisions.append(IdentityDecision(
                    link.pk, link.match_id, link.external_match_id,
                    "LATEST_SOURCE_DRIFT",
                ))
                continue
            snapshots = _two_matching_observations(link, observations)
            if snapshots:
                decisions.append(IdentityDecision(
                    link.pk, link.match_id, link.external_match_id,
                    "VERIFIABLE", snapshots,
                ))
                continue
            status = "INSUFFICIENT_EXACT_EVIDENCE"
        decisions.append(IdentityDecision(
            link.pk, link.match_id, link.external_match_id, status,
        ))
    return decisions


def apply_promiedos_identity(decisions, now=None):
    """Revalidate evidence and unique match under row lock before promotion."""
    now = now or timezone.now()
    changed = 0
    for decision in decisions:
        if decision.status != "VERIFIABLE" or len(decision.snapshot_ids) != 2:
            continue
        with transaction.atomic():
            link = (
                ProviderMatchLink.objects.select_for_update()
                .select_related(
                    "provider", "match", "match__home_team",
                    "match__away_team", "match__tournament",
                )
                .filter(pk=decision.link_id, provider__slug="promiedos",
                        provider__is_enabled=True)
                .first()
            )
            if (
                link is None or not link.is_safe or link.is_verified
                or link.match_id != decision.match_id
                or link.external_match_id != decision.external_id
                or link.resolution_method not in ALLOWED_METHODS
                or not now - timedelta(hours=5)
                <= link.match.start_timestamp <= now + timedelta(hours=30)
                or not _match_unique(link)
            ):
                continue
            snapshots = list(
                ProviderRawSnapshot.objects.filter(
                    pk__in=decision.snapshot_ids,
                    provider=link.provider,
                    capability="fixtures",
                    semantic_status="success",
                    request_key__startswith="games:",
                    fetched_at__gte=now - timedelta(hours=36),
                    fetched_at__lte=now,
                )
            )
            if len(snapshots) != 2:
                continue
            observations = []
            for snapshot in snapshots:
                fingerprint = _source_fingerprints(snapshot.payload).get(
                    link.external_match_id
                )
                if fingerprint is None:
                    break
                observations.append(
                    (snapshot.pk, snapshot.fetched_at, fingerprint)
                )
            if len(observations) != 2 or set(
                _two_matching_observations(link, observations)
            ) != set(decision.snapshot_ids):
                continue

            evidence = dict(link.evidence) if isinstance(link.evidence, dict) else {}
            evidence["live_identity_verification"] = {
                "version": VERIFICATION_VERSION,
                "verified_at": now.isoformat(),
                "observation_ids": sorted(decision.snapshot_ids),
                "basis": "exact_team_league_names_source_ids_kickoff_unique_repeat",
            }
            link.evidence = evidence
            link.is_verified = True
            link.save(update_fields=["is_verified", "evidence", "updated_at"])
            changed += 1
    return changed
