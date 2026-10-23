"""Normalize safe BSD RAW to existing generic observations; no provider HTTP.

Keeps EVERY source field in immutable ProviderRawSnapshot.payload. Canonical
stats use only documented, non-ambiguous keys. Estimated xG remains separate
metadata, never training-grade measured xG. Predicted XI is not confirmed XI.
"""
from __future__ import annotations

from collections import Counter
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import Q, Subquery
from django.utils import timezone

from provider_data.models import (
    Provider, ProviderEntityLink, ProviderLineupPlayerObservation,
    ProviderMatchLink, ProviderMatchLineupObservation,
    ProviderMatchStatisticsObservation, ProviderRawSnapshot,
    ProviderSnapshotProcessing,
)
from provider_data.services.bsd_identity import ensure_bsd_verified
from provider_data.normalizers.bsd_football import (
    STATS_VERSION, LINEUPS_VERSION, normalize_stats, normalize_lineups,
)

CAPS = (("team_match_stats", "stats"), ("lineups", "lineups"))


def verified_link(provider, snapshot):
    """Find one strictly verified canonical fixture with matching native ID."""
    return ProviderMatchLink.objects.filter(
        provider=provider, external_match_id=snapshot.external_match_id,
        is_safe=True,
        source_kickoff__isnull=False,
    ).select_related("match", "match__home_team", "match__away_team").first()


def persist_snapshot(snapshot, link, *, dry_run=False):
    """One immutable RAW input -> one typed observation; return outcome."""
    kind = snapshot.capability
    if kind == "team_match_stats":
        result = normalize_stats(snapshot.payload)
        if not result["stats"]:
            return "UNMAPPED"
        if dry_run:
            return "READY"
        with transaction.atomic():
            ProviderMatchStatisticsObservation.objects.update_or_create(
                snapshot=snapshot,
                defaults={
                    "provider": snapshot.provider, "match": link.match,
                    "external_match_id": snapshot.external_match_id,
                    "normalization_version": STATS_VERSION,
                    "stats": result["stats"], "conflicts": result["conflicts"],
                    "source_types": result["source_types"],
                    "available_pair_count": result["available_pair_count"],
                    "conflict_count": result["conflict_count"],
                    "is_complete": result["is_complete"],
                    "metadata": result["metadata"],
                },
            )
        return "STATS_SAVED"

    if kind == "lineups":
        result = normalize_lineups(snapshot.payload)
        # Do not write predicted lineups as official, and do not create empty XI.
        if (result["metadata"].get("lineup_status") != "confirmed"
                or not result["players"]):
            return "NOT_CONFIRMED"
        if dry_run:
            return "READY"
        ids = [x["external_player_id"] for x in result["players"]
               if x["external_player_id"]]
        links = {
            x.external_id: x for x in ProviderEntityLink.objects.filter(
                provider=snapshot.provider, entity_type="player",
                external_id__in=ids,
            )
        }
        with transaction.atomic():
            lineup, _ = ProviderMatchLineupObservation.objects.update_or_create(
                snapshot=snapshot,
                defaults={
                    "provider": snapshot.provider, "match": link.match,
                    "external_match_id": snapshot.external_match_id,
                    "normalization_version": LINEUPS_VERSION,
                    "home_formation": result["home_formation"],
                    "away_formation": result["away_formation"],
                    "home_starter_count": result["home_starter_count"],
                    "away_starter_count": result["away_starter_count"],
                    "home_squad_count": result["home_squad_count"],
                    "away_squad_count": result["away_squad_count"],
                    "is_complete": result["is_complete"],
                    "metadata": result["metadata"],
                },
            )
            lineup.players.all().delete()
            ProviderLineupPlayerObservation.objects.bulk_create([
                ProviderLineupPlayerObservation(
                    lineup=lineup, provider=snapshot.provider, match=link.match,
                    player_entity_link=links.get(item["external_player_id"]),
                    external_match_id=snapshot.external_match_id,
                    external_team_id=(link.external_home_team_id
                                      if item["side"] == "home"
                                      else link.external_away_team_id),
                    external_player_id=item["external_player_id"],
                    external_player_code=item["external_player_code"],
                    player_name=item["player_name"], side=item["side"],
                    row_index=item["row_index"], starter=item["starter"],
                    shirt_number=item["shirt_number"],
                    lineup_position=item["lineup_position"],
                    position_group=item["position_group"],
                    metadata=item["metadata"],
                )
                for item in result["players"]
            ])
        return "LINEUPS_SAVED"
    return "UNSUPPORTED"


class Command(BaseCommand):
    help = "BSD RAW -> typed statistics/confirmed lineups; no HTTP, no model writes."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--from-archive", action="store_true",
                            help="Replay exact saved BSD /events/<id>/{stats,lineups}/; HTTP=0")
        parser.add_argument("--after-link-id", type=int, default=0,
                            help="Restart after an exact verified ProviderMatchLink PK")
        parser.add_argument("--limit", type=int, default=250)
        parser.add_argument("--recent-hours", type=int, default=0,
                            help="Limit to source snapshots fetched recently; 0 = all")

    def handle(self, *args, **opts):
        limit = opts["limit"]
        if not 1 <= limit <= 500:
            raise ValueError("BSD normalizer limit must be 1..500")
        recent_hours = opts["recent_hours"]
        if not 0 <= recent_hours <= 720:
            raise ValueError("BSD recent-hours must be 0..720")
        if opts["from_archive"]:
            from provider_data.services.bsd_archive_recovery import (
                recover_saved_bsd_match_details,
            )
            report = recover_saved_bsd_match_details(
                apply=opts["apply"], limit=limit,
                after_link_id=opts["after_link_id"],
            )
            self.stdout.write("BSD ARCHIVE RECOVERY: %s HTTP=0 %s" % (
                "APPLY" if opts["apply"] else "PREVIEW",
                dict(sorted(report.items())),
            ))
            return
        if opts["after_link_id"] != 0:
            raise ValueError("--after-link-id requires --from-archive")
        provider = Provider.objects.filter(slug="bsd_football", is_enabled=True).first()
        if provider is None:
            self.stdout.write("BSD NORMALIZE: provider disabled")
            return
        out = Counter()
        remaining = limit
        verified_ids = ProviderMatchLink.objects.filter(
            provider=provider, is_safe=True,
        ).values("external_match_id")
        # Filter not-yet-normalized BEFORE limiting, so newer cached results
        # cannot block the entire historical backlog.
        for capability, kind in CAPS:
            if remaining <= 0:
                break
            qs = ProviderRawSnapshot.objects.filter(
                provider=provider, capability=capability, semantic_status="success",
                external_match_id__in=Subquery(verified_ids),
            ).filter(
                Q(processing__isnull=True)
                | Q(processing__metadata__bsd_normalizer_done__isnull=True)
                | Q(processing__metadata__bsd_normalizer_done=False)
            )
            if recent_hours:
                qs = qs.filter(fetched_at__gte=timezone.now() -
                               timedelta(hours=recent_hours))
            qs = (qs.filter(normalized_match_statistics__isnull=True)
                  if kind == "stats"
                  else qs.filter(normalized_lineup__isnull=True))
            for snap in qs.order_by("-fetched_at", "-pk")[:remaining].iterator(chunk_size=100):
                remaining -= 1
                link = verified_link(provider, snap)
                if link is None:
                    outcome = "IDENTITY_BLOCKED"
                elif (not link.is_verified and
                      (not opts["apply"] or not ensure_bsd_verified(link))):
                    outcome = "IDENTITY_BLOCKED"
                elif link.source_kickoff is None or abs(
                    (link.source_kickoff - link.match.start_timestamp).total_seconds()
                ) > 300:
                    outcome = "KICKOFF_BLOCKED"
                else:
                    outcome = persist_snapshot(snap, link, dry_run=not opts["apply"])
                out[outcome] += 1
                if opts["apply"]:
                    # Unsupported/partial shapes remain in immutable RAW and
                    # do not starve later snapshots in every timer cycle.
                    progress, _ = ProviderSnapshotProcessing.objects.get_or_create(
                        snapshot=snap
                    )
                    progress.normalization_status = (
                        "success" if outcome.endswith("_SAVED") else "empty"
                    )
                    progress.resolution_status = (
                        "success" if outcome not in (
                            "IDENTITY_BLOCKED", "KICKOFF_BLOCKED"
                        ) else "empty"
                    )
                    progress.processed_at = timezone.now()
                    progress.last_attempt_at = timezone.now()
                    progress.metadata = {
                        **(progress.metadata or {}),
                        "bsd_normalizer_done": True,
                        "bsd_normalizer_outcome": outcome,
                        "bsd_normalizer_version": (
                            STATS_VERSION if kind == "stats" else LINEUPS_VERSION
                        ),
                    }
                    progress.save()
        self.stdout.write("BSD NORMALIZE: %s %s" % (
            "APPLY" if opts["apply"] else "PREVIEW",
            dict(sorted(out.items())),
        ))
