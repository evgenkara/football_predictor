"""M1: verify exact BSD fixture links with already saved match detail evidence.

A preview makes no writes. --apply touches *only* ProviderMatchLink verification,
not canonical football entities, RAW, Product Sync, LIVE or model training.
"""
from __future__ import annotations

from collections import Counter
from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Exists, F, OuterRef, Q, Value
from django.db.models.functions import Concat
from django.utils import timezone

from provider_data.archive_models import ProviderArchiveReceipt
from provider_data.models import ProviderMatchLink
from provider_data.services.bsd_identity import strict_bsd_identity


RULE = "bsd_exact_names_teams_kickoff_saved_archive_v1"


def verify_saved_bsd(*, apply=False, limit=500, after_link_id=0, days=365, now=None):
    if type(limit) is not int or not 1 <= limit <= 1000:
        raise ValueError("limit must be 1..1000")
    if type(after_link_id) is not int or after_link_id < 0:
        raise ValueError("after_link_id must be >= 0")
    if type(days) is not int or not 1 <= days <= 365:
        raise ValueError("days must be 1..365")
    now = now or timezone.now()

    def stored(suffix):
        return ProviderArchiveReceipt.objects.filter(
            provider_id=OuterRef("provider_id"),
            endpoint=Concat(
                Value("/events/"), OuterRef("external_match_id"),
                Value("/" + suffix + "/"),
            ),
            http_status__gte=200, http_status__lt=300,
            payload_json_valid=True,
            observed_at__gte=OuterRef("match__start_timestamp") + timedelta(minutes=105),
            observed_at__lte=now,
        )

    links = (
        ProviderMatchLink.objects.filter(
            provider__slug="bsd_football", provider__is_enabled=True,
            is_safe=True, is_verified=False, pk__gt=after_link_id,
            match__status="finished",
            match__start_timestamp__gte=now - timedelta(days=days),
            match__start_timestamp__lt=now - timedelta(hours=2),
            source_kickoff__isnull=False,
        )
        .annotate(_has_stats=Exists(stored("stats")),
                  _has_lineups=Exists(stored("lineups")))
        .filter(Q(_has_stats=True) | Q(_has_lineups=True))
        .select_related("provider", "match", "match__home_team", "match__away_team")
        .order_by("pk")[:limit]
    )
    out = Counter()
    for link in links:
        out["scanned"] += 1
        out["next_after_link_id"] = link.pk
        if not strict_bsd_identity(link):
            out["name_or_identity_blocked"] += 1
            continue
        if (link.external_home_team_id == link.external_away_team_id
                or ProviderMatchLink.objects.filter(
                    provider_id=link.provider_id, match_id=link.match_id,
                ).exclude(pk=link.pk).exists()):
            out["collision_blocked"] += 1
            continue
        # A saved full-time score is independent source corroboration when
        # both scores exist. Never silently accept conflicting final outcomes.
        if (link.source_home_score is not None
                and link.source_away_score is not None
                and link.match.home_score is not None
                and link.match.away_score is not None
                and (link.source_home_score, link.source_away_score)
                != (link.match.home_score, link.match.away_score)):
            out["score_conflict_blocked"] += 1
            continue
        out["ready"] += 1
        if not apply:
            continue
        with transaction.atomic():
            current = ProviderMatchLink.objects.select_for_update().select_related(
                "provider", "match", "match__home_team", "match__away_team",
            ).get(pk=link.pk)
            if current.is_verified:
                out["already_verified"] += 1
                continue
            if (not strict_bsd_identity(current)
                    or current.match.status != "finished"
                    or ProviderMatchLink.objects.filter(
                        provider_id=current.provider_id, match_id=current.match_id,
                    ).exclude(pk=current.pk).exists()
                    or (current.source_home_score is not None
                        and current.source_away_score is not None
                        and current.match.home_score is not None
                        and current.match.away_score is not None
                        and (current.source_home_score, current.source_away_score)
                        != (current.match.home_score, current.match.away_score))):
                out["race_blocked"] += 1
                continue
            evidence = current.evidence if isinstance(current.evidence, dict) else {}
            current.evidence = {
                **evidence, "verified_rule": RULE,
                "verification_is_offline": True,
                "model_eligible": False,
            }
            current.is_verified = True
            current.save(update_fields=["is_verified", "evidence", "updated_at"])
            out["verified_links"] += 1
    out["http"] = 0
    out["model_promotions"] = 0
    return dict(sorted(out.items()))


class Command(BaseCommand):
    help = "Verify only BSD links backed by saved archive and exact oriented identity; HTTP=0."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--limit", type=int, default=500)
        parser.add_argument("--after-link-id", type=int, default=0)
        parser.add_argument("--days", type=int, default=365)

    def handle(self, *args, **options):
        try:
            results = verify_saved_bsd(
                apply=options["apply"], limit=options["limit"],
                after_link_id=options["after_link_id"],
                days=options["days"],
            )
        except ValueError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write("BSD SAVED STRICT IDENTITY: " + repr(results))
