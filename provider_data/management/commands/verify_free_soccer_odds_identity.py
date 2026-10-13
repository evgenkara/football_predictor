"""Offline dual-source proof for free soccer odds identity.

No network, no guessing from fuzzy names. Two *independent* providers must
agree on the same unique canonical fixture, oriented clubs and kickoff.
Produces verified ProviderMatchLink rows, never a direct product/model write.
"""
from collections import Counter, defaultdict
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from football.models import Match
from provider_data.models import ProviderMatchLink
from provider_data.management.commands.collect_soccer_odds_feeds import _normalize_name

SOURCES = ("propline", "the_odds_api")
RULE = "free_soccer_two_independent_sources_exact_fixture_v1"


def _exact(link):
    """Reconfirm evidence against the live canonical fixture, not just flags."""
    match = link.match
    if not (link.is_safe and link.evidence and
            link.evidence.get("method") == "exact_names_time_120s" and
            link.source_kickoff and timezone.is_aware(link.source_kickoff)):
        return False
    if abs((match.start_timestamp - link.source_kickoff).total_seconds()) > 120:
        return False
    if (_normalize_name(link.external_home_name) !=
            _normalize_name(match.home_team.name) or
            _normalize_name(link.external_away_name) !=
            _normalize_name(match.away_team.name)):
        return False
    possible = Match.objects.filter(
        start_timestamp__gte=link.source_kickoff - timedelta(seconds=120),
        start_timestamp__lte=link.source_kickoff + timedelta(seconds=120),
        home_team__name__iexact=match.home_team.name,
        away_team__name__iexact=match.away_team.name,
    ).values_list("pk", flat=True)[:2]
    return list(possible) == [match.pk]


def verify(*, apply=False, limit=200):
    if not 1 <= limit <= 1000:
        raise ValueError("limit must be 1..1000")
    # Start from unresolved work, then fetch both independent source rows.
    # Limiting the mixed feed directly could cut the corroborating row off
    # for high-volume matchdays and starve older unresolved candidates.
    ids = list(ProviderMatchLink.objects.filter(
        provider__slug__in=SOURCES, is_safe=True, is_verified=False,
    ).order_by("-pk").values_list("match_id", flat=True)[:limit])
    candidates = list(ProviderMatchLink.objects.filter(
        provider__slug__in=SOURCES, match_id__in=set(ids),
    ).select_related("provider", "match", "match__home_team",
                     "match__away_team").order_by("pk"))
    by_match = defaultdict(list)
    for link in candidates:
        by_match[link.match_id].append(link)
    result = Counter()
    result["candidates"] = len(candidates)
    for match_id, links in by_match.items():
        by_source = defaultdict(list)
        for link in links:
            by_source[link.provider.slug].append(link)
        # A second native event mapped to this fixture makes the proof
        # ambiguous. Require exactly one from each *distinct* feed.
        if any(len(group) != 1 for group in by_source.values()):
            result["ambiguous"] += 1
            continue
        if set(by_source) != set(SOURCES):
            result["awaiting_independent_source"] += 1
            continue
        pair = [by_source[source][0] for source in SOURCES]
        if not all(_exact(link) for link in pair):
            result["failed_strict_identity"] += 1
            continue
        if any(ProviderMatchLink.objects.filter(
            provider=link.provider, external_match_id=link.external_match_id,
        ).exclude(pk=link.pk).exists() for link in pair):
            result["native_id_collision"] += 1
            continue
        if all(link.is_verified for link in pair):
            result["already_verified"] += 1
            continue
        result["ready"] += 1
        if not apply:
            continue
        with transaction.atomic():
            locked = list(ProviderMatchLink.objects.select_for_update().filter(
                pk__in=[link.pk for link in pair],
            ).select_related("provider", "match", "match__home_team",
                             "match__away_team").order_by("pk"))
            if len(locked) != 2 or not all(_exact(link) for link in locked):
                result["race_conflict"] += 1
                continue
            if any(ProviderMatchLink.objects.filter(
                provider=link.provider, external_match_id=link.external_match_id,
            ).exclude(pk=link.pk).exists() for link in locked):
                result["race_conflict"] += 1
                continue
            for link in locked:
                link.is_verified = True
                link.resolution_method = "exact"
                link.confidence = 1.0
                peer = next(row for row in locked if row.provider_id != link.provider_id)
                link.evidence = {
                    **(link.evidence or {}),
                    "verified_rule": RULE,
                    "corroborating_provider": peer.provider.slug,
                    "corroborating_native_event_id": peer.external_match_id,
                    "model_eligible": False,
                    "product_eligible": False,
                }
                link.save(update_fields=[
                    "is_verified", "resolution_method", "confidence", "evidence",
                ])
            result["verified_links"] += 2
    result["http"] = 0
    result["model_promotions"] = 0
    return dict(result)


class Command(BaseCommand):
    help = "Independently confirm free odds fixture identities (no HTTP)."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--limit", type=int, default=200)

    def handle(self, *args, **kwargs):
        self.stdout.write("FREE ODDS VERIFIED: " + repr(
            verify(apply=kwargs["apply"], limit=kwargs["limit"])
        ))
