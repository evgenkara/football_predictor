"""Promote only GOAL fixtures independently confirmed by API-Football IDs.

The GOAL fixture collector already requires exact oriented team names but
deliberately leaves links unverified. An external API-Football Match ID
crosswalk provides a second, independent proof without another HTTP request.
Never confirm a fuzzy match, a reversed fixture, or an inconsistent identity.
"""
from __future__ import annotations

from collections import Counter
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.db.models.fields.json import KeyTextTransform
from django.utils import timezone

from football.models import ExternalMatchId, Match, RawMatchData
from provider_data.management.commands.collect_goal_api import name_key, parse_utc
from provider_data.models import (
    ProviderMatchLink, ProviderMatchStatisticsObservation,
    ProviderMatchLineupObservation,
)

RULE = "goal_api_football_id_exact_teams_kickoff_v1"
SAVED_RULE = "goal_api_independent_saved_api_fixture_v1"


def _saved_api_fixture_proof(match, api_id):
    """One canonical API-Football fixture payload proves the independent ID.

    The match PK, provider-native GOAL event ID, and fixture names by
    themselves are NOT an official cross-provider identifier.
    """
    raw = RawMatchData.objects.filter(
        match_id=match.pk, provider="api_football", data_type="fixture",
    ).values_list("data", flat=True).first()
    if not isinstance(raw, dict):
        return False
    rows = raw.get("response")
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        return False
    fixture = rows[0].get("fixture")
    teams = rows[0].get("teams")
    if not isinstance(fixture, dict) or not isinstance(teams, dict):
        return False
    if str(fixture.get("id") or "") != api_id:
        return False
    kickoff = parse_utc(fixture.get("date"))
    if (kickoff is None or not match.start_timestamp
            or abs((kickoff - match.start_timestamp).total_seconds()) > 120):
        return False
    for side, team in (("home", match.home_team), ("away", match.away_team)):
        row = teams.get(side)
        if not isinstance(row, dict) or not name_key(row.get("name")):
            return False
        if name_key(row["name"]) != name_key(team.name):
            return False
    # A different stored official fixture ID for the same canonical match
    # is a contradiction, not an invitation to pick one.
    if ExternalMatchId.objects.filter(
        provider="api_football", match_id=match.pk,
    ).exclude(external_id=api_id).exists():
        return False
    return True


def strict_goal_api_proof(link):
    match = link.match
    evidence = link.evidence if isinstance(link.evidence, dict) else {}
    if (link.provider.slug != "goal_api"
            or not link.is_safe
            or evidence.get("resolver_version") != "goal_exact_v1"
            or not link.external_match_id
            or not link.external_home_team_id
            or not link.external_away_team_id
            or link.external_home_team_id == link.external_away_team_id
            or not link.source_kickoff
            or timezone.is_naive(link.source_kickoff)
            or not match.start_timestamp):
        return False
    if abs((link.source_kickoff - match.start_timestamp).total_seconds()) > 120:
        return False
    home, away = name_key(link.external_home_name), name_key(link.external_away_name)
    if (not home or not away or home == away
            or home != name_key(match.home_team.name)
            or away != name_key(match.away_team.name)):
        return False
    # Stored resolver evidence must independently agree with the exact
    # oriented names. Neither fuzzy labels nor source alias guesses qualify.
    if (evidence.get("source_home_key") != home
            or evidence.get("source_away_key") != away
            or evidence.get("canonical_home_key") != home
            or evidence.get("canonical_away_key") != away):
        return False
    api_id = str(evidence.get("apiId") or "").strip()
    if not api_id.isdigit() or int(api_id) <= 0:
        return False
    official_id_confirmed = ExternalMatchId.objects.filter(
        provider="api_football", match_id=match.pk, external_id=api_id,
    ).exists()
    if not official_id_confirmed and not _saved_api_fixture_proof(match, api_id):
        return False
    # No second canonical match for the same oriented fixture/time window.
    if Match.objects.filter(
        home_team_id=match.home_team_id, away_team_id=match.away_team_id,
        start_timestamp__gte=link.source_kickoff - timedelta(seconds=120),
        start_timestamp__lte=link.source_kickoff + timedelta(seconds=120),
    ).exclude(pk=match.pk).exists():
        return False
    # One native GOAL fixture ID cannot independently refer to two matches,
    # and two different GOAL events cannot claim the same canonical fixture.
    if ProviderMatchLink.objects.filter(
        provider_id=link.provider_id,
        external_match_id=link.external_match_id,
    ).exclude(pk=link.pk).exists():
        return False
    if ProviderMatchLink.objects.filter(
        provider_id=link.provider_id, match_id=match.pk,
    ).exclude(pk=link.pk).exists():
        return False
    return True


def verify(*, apply=False, limit=200):
    if not 1 <= limit <= 1000:
        raise ValueError("limit must be between 1 and 1000")
    # A fixed newest-200 queue can permanently starve older provable
    # fixtures. Select only links whose GOAL apiId already agrees with
    # the independently saved API-Football ID on the *same* canonical match.
    # PostgreSQL ->> JSON extraction produces the exact text ID.
    official = ExternalMatchId.objects.filter(
        provider="api_football", match_id=OuterRef("match_id"),
        external_id=OuterRef("goal_api_id"),
    )
    stats = ProviderMatchStatisticsObservation.objects.filter(
        provider_id=OuterRef("provider_id"),
        external_match_id=OuterRef("external_match_id"),
    )
    lineups = ProviderMatchLineupObservation.objects.filter(
        provider_id=OuterRef("provider_id"),
        external_match_id=OuterRef("external_match_id"),
    )
    saved_fixture = RawMatchData.objects.filter(
        match_id=OuterRef("match_id"),
        provider="api_football", data_type="fixture",
    )
    links = (ProviderMatchLink.objects.filter(
        provider__slug="goal_api", is_safe=True, is_verified=False,
        evidence__resolver_version="goal_exact_v1",
    ).annotate(
        goal_api_id=KeyTextTransform("apiId", "evidence"),
    ).annotate(
        official_id_confirmed=Exists(official),
        has_saved_fixture=Exists(saved_fixture),
        has_saved_stats=Exists(stats), has_saved_lineup=Exists(lineups),
    ).filter(
        Q(official_id_confirmed=True) | Q(has_saved_fixture=True),
    ).select_related(
        "provider", "match", "match__home_team", "match__away_team",
    ).order_by(
        "-official_id_confirmed", "-has_saved_stats",
        "-has_saved_lineup", "-match__start_timestamp", "-pk",
    )[:limit])
    out = Counter()
    for link in links:
        out["candidates"] += 1
        if not strict_goal_api_proof(link):
            out["insufficient_independent_proof"] += 1
            continue
        out["ready"] += 1
        if not apply:
            continue
        with transaction.atomic():
            current = (ProviderMatchLink.objects.select_for_update()
                .select_related(
                    "provider", "match", "match__home_team", "match__away_team",
                ).get(pk=link.pk))
            if current.is_verified:
                continue
            if not strict_goal_api_proof(current):
                out["race_blocked"] += 1
                continue
            evidence = dict(current.evidence or {})
            api_id = str(evidence.get("apiId") or "").strip()
            independently_registered = ExternalMatchId.objects.filter(
                provider="api_football", match_id=current.match_id,
                external_id=api_id,
            ).exists()
            evidence["verified_rule"] = (
                RULE if independently_registered else SAVED_RULE
            )
            evidence["independent_id_source"] = (
                "ExternalMatchId" if independently_registered
                else "RawMatchData.api_football.fixture"
            )
            evidence["api_football_fixture_id"] = str(evidence["apiId"])
            evidence["verification_is_offline"] = True
            evidence["model_eligible"] = False
            current.evidence = evidence
            current.is_verified = True
            current.resolution_method = "exact"
            current.confidence = 1.0
            current.save(update_fields=[
                "is_verified", "resolution_method", "confidence", "evidence",
            ])
            out["verified_links"] += 1
    # 'candidates' have a stored independent ID crosswalk or a canonical
    # API-Football fixture payload; strict_goal_api_proof validates its
    # exact ID, kickoff and oriented teams before any write.
    out["http"] = 0
    out["model_promotions"] = 0
    return dict(out)


class Command(BaseCommand):
    help = "Offline GOAL cross-provider fixture identity gate; zero HTTP."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--limit", type=int, default=200)

    def handle(self, *args, **options):
        self.stdout.write("GOAL STRICT IDENTITY: " + repr(verify(
            apply=options["apply"], limit=options["limit"],
        )))
