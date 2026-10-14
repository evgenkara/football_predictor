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
from django.db.models import Exists, OuterRef
from django.db.models.fields.json import KeyTextTransform
from django.utils import timezone

from football.models import ExternalMatchId, Match
from provider_data.management.commands.collect_goal_api import name_key
from provider_data.models import (
    ProviderMatchLink, ProviderMatchStatisticsObservation,
    ProviderMatchLineupObservation,
)

RULE = "goal_api_football_id_exact_teams_kickoff_v1"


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
    if not ExternalMatchId.objects.filter(
        provider="api_football", match_id=match.pk, external_id=api_id,
    ).exists():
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
    links = (ProviderMatchLink.objects.filter(
        provider__slug="goal_api", is_safe=True, is_verified=False,
        evidence__resolver_version="goal_exact_v1",
    ).annotate(
        goal_api_id=KeyTextTransform("apiId", "evidence"),
    ).annotate(
        official_id_confirmed=Exists(official),
        has_saved_stats=Exists(stats), has_saved_lineup=Exists(lineups),
    ).filter(
        official_id_confirmed=True,
    ).select_related(
        "provider", "match", "match__home_team", "match__away_team",
    ).order_by(
        "-has_saved_stats", "-has_saved_lineup", "-match__start_timestamp", "-pk",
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
            evidence["verified_rule"] = RULE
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
    # 'candidates' are proven cross-provider ID matches, not arbitrary
    # links lacking an independent identifier. A zero count is actionable.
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
