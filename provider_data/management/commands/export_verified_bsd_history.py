"""Bounded manual BSD finished-match recovery -> existing schema-5 Product Sync.

M1 keeps the large immutable archive locally. This command exports only
exact-match, verified, finished-match typed statistics and confirmed lineups
as a small idempotent product delta with canonical fixture dependencies.

Preview is strictly read-only; --apply explicitly projects selected records
and writes a gzip payload for the EXISTING web importer. No provider HTTP.
"""
from __future__ import annotations

import json
from datetime import timedelta
from types import SimpleNamespace

from django.core.management.base import BaseCommand, CommandError
from django.db.models import Exists, F, OuterRef, Q
from django.utils import timezone

from provider_data.models import (
    ProviderMatchLink, ProviderMatchStatisticsObservation,
    ProviderMatchLineupObservation,
)
from provider_data.publication_policy import eligible_native_matches
from provider_data.services.multisource_match_center import (
    VERSION, project_multisource_details,
)
from predictions.services.product_sync import (
    build_live_delta_payload, write_product_payload,
)

SOURCE_VERSION = "bsd_archive_offline_replay_v1"
KINDS = ("statistics", "lineups")


def eligible_bsd_history(*, now, days, after_match_id, limit):
    """Indexed verified-link selection; applies current/previous season policy."""
    stats = ProviderMatchStatisticsObservation.objects.filter(
        match_id=OuterRef("match_id"),
        provider_id=OuterRef("provider_id"),
        external_match_id=OuterRef("external_match_id"),
        snapshot__collector_version=SOURCE_VERSION,
        available_pair_count__gte=2,
    )
    lineups = ProviderMatchLineupObservation.objects.filter(
        match_id=OuterRef("match_id"),
        provider_id=OuterRef("provider_id"),
        external_match_id=OuterRef("external_match_id"),
        snapshot__collector_version=SOURCE_VERSION,
        home_starter_count__gte=7, away_starter_count__gte=7,
    )
    links = list(
        ProviderMatchLink.objects.filter(
            provider__slug="bsd_football", provider__is_enabled=True,
            is_safe=True, is_verified=True,
            match__status="finished",
            match__start_timestamp__gte=now - timedelta(days=days),
            match__start_timestamp__lt=now - timedelta(hours=30),
            match_id__gt=after_match_id,
            source_kickoff__gte=F("match__start_timestamp") - timedelta(minutes=5),
            source_kickoff__lte=F("match__start_timestamp") + timedelta(minutes=5),
        ).annotate(_stats=Exists(stats), _xi=Exists(lineups)).filter(
            Q(_stats=True) | Q(_xi=True),
        ).order_by("match_id", "pk").distinct("match_id")[:limit]
    )
    if not links:
        return [], after_match_id, 0
    # Public Match Center must not expose old seasons of defunct tournaments.
    observations = [
        SimpleNamespace(provider_id=link.provider_id,
                        external_id=link.external_match_id,
                        entity_type="match_statistics")
        for link in links
    ]
    public_pairs = eligible_native_matches(observations, now=now)
    selected = [
        link.match_id for link in links
        if (link.provider_id, link.external_match_id) in public_pairs
    ]
    return selected, links[-1].match_id, len(links) - len(selected)


def verified_product_rows(rows, *, match_ids):
    """No unrelated historical/canonical RAW; only archive-backed BSD facts."""
    stats = ProviderMatchStatisticsObservation.objects.filter(
        match_id__in=match_ids, provider__slug="bsd_football",
        snapshot__collector_version=SOURCE_VERSION,
    ).values_list("match_id", "snapshot_id")
    xi = ProviderMatchLineupObservation.objects.filter(
        match_id__in=match_ids, provider__slug="bsd_football",
        snapshot__collector_version=SOURCE_VERSION,
    ).values_list("match_id", "snapshot_id")
    allowed = {
        (mid, "statistics", snapshot) for mid, snapshot in stats
    } | {
        (mid, "lineups", snapshot) for mid, snapshot in xi
    }
    return [
        row for row in rows
        if row.get("provider") == "bsd_football"
        and row.get("data_type") in KINDS
        and isinstance(row.get("data"), dict)
        and isinstance(row["data"].get("_source"), dict)
        and row["data"]["_source"].get("normalizer") == VERSION
        and row["data"]["_source"].get("provider") == "bsd_football"
        and type(row["data"]["_source"].get("snapshot_id")) is int
        and (row["match_id"], row["data_type"],
             row["data"]["_source"]["snapshot_id"]) in allowed
    ]


class Command(BaseCommand):
    help = "Export bounded verified BSD finished-history delta for existing web importer; HTTP=0."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--output", help="Gzip schema-5 payload (requires --apply)")
        parser.add_argument("--days", type=int, default=365)
        parser.add_argument("--after-match-id", type=int, default=0)
        parser.add_argument("--limit", type=int, default=100)
        parser.add_argument("--skip-empty", action="store_true",
                            help="For the automatic cursor runner: skip already-blocked pages")

    def handle(self, *args, **opts):
        days = opts["days"]
        limit = opts["limit"]
        after = opts["after_match_id"]
        if not 1 <= days <= 365 or not 1 <= limit <= 100 or after < 0:
            raise CommandError("days=1..365; limit=1..100; after-match-id >= 0")
        if opts["apply"] and not opts["output"]:
            raise CommandError("--apply requires --output")
        if not opts["apply"] and opts["output"]:
            raise CommandError("--output requires --apply")

        now = timezone.now()
        match_ids, next_after, excluded = eligible_bsd_history(
            now=now, days=days, after_match_id=after, limit=limit,
        )
        result = {
            "selected_matches": len(match_ids),
            "excluded_non_public_season": excluded,
            "next_after_match_id": next_after,
            "http": 0,
        }
        if not match_ids:
            self.stdout.write("BSD HISTORY PRODUCT: " + json.dumps(result, sort_keys=True))
            return

        projected = project_multisource_details(
            now=now, historical_days=days,
            match_ids=match_ids, limit=500, apply=opts["apply"],
        )
        result["projection"] = {
            key: value for key, value in projected.items()
            if key.startswith("bsd_football.")
        }
        if not opts["apply"]:
            self.stdout.write("BSD HISTORY PRODUCT PREVIEW: "
                              + json.dumps(result, sort_keys=True))
            return

        payload = build_live_delta_payload(
            now=timezone.now(), since=now - timedelta(minutes=1),
            explicit_match_ids=match_ids, max_matches=100,
        )
        section = payload["sections"]["football.RawMatchData"]
        section["rows"] = verified_product_rows(
            section["rows"], match_ids=match_ids,
        )
        # A selected fixture without successfully projected archive facts must
        # not be presented as a delivered/updated Match Center fixture.
        shipped_matches = {row["match_id"] for row in section["rows"]}
        if not shipped_matches:
            if not opts["skip_empty"]:
                raise CommandError("No verified archive-backed BSD data to export")
            result["exported_matches"] = 0
            result["exported_raw"] = 0
            result["unpublished_selected"] = len(match_ids)
            self.stdout.write("BSD HISTORY PRODUCT EMPTY: " +
                              json.dumps(result, sort_keys=True))
            return
        if len(shipped_matches) != len(match_ids):
            # Malformed/partial archived XI must not block delivery of other
            # verified fixtures from this same bounded page. Rebuild exact
            # dependencies for the publishable subset only.
            subset = build_live_delta_payload(
                now=timezone.now(), since=now - timedelta(minutes=1),
                explicit_match_ids=sorted(shipped_matches), max_matches=100,
            )
            subset["sections"]["football.RawMatchData"]["rows"] = [
                row for row in section["rows"]
                if row["match_id"] in shipped_matches
            ]
            payload = subset
        result["unpublished_selected"] = len(match_ids) - len(shipped_matches)
        result["exported_raw"] = len(payload["sections"]["football.RawMatchData"]["rows"])
        result["exported_matches"] = len(shipped_matches)
        write_product_payload(payload, opts["output"])
        result["output"] = opts["output"]
        self.stdout.write("BSD HISTORY PRODUCT APPLY: "
                          + json.dumps(result, sort_keys=True))
