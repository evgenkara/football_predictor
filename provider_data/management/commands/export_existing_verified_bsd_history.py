"""M1: safely deliver existing verified BSD Match Center facts without replacing them.

These local RawMatchData rows predate the saved-archive recovery bridge and
therefore cannot be exported through its archive-snapshot whitelist. Export
only rows whose entire response can be reproduced from the exact immutable
typed snapshot named in the row's own provenance. Zero HTTP/DB writes.

The VPS dry-run MUST reject any updates before the produced file is imported:
this is a historical, create-only transport, NOT a reconciliation overwrite.
"""
from __future__ import annotations

import json
from collections import Counter
from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.db.models import F
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from football.models import Match, RawMatchData
from predictions.services.product_sync import (
    build_live_delta_payload, write_product_payload,
)
from provider_data.management.commands.export_verified_bsd_history import (
    SOURCE_VERSION, eligible_bsd_history,
)
from provider_data.models import (
    ProviderMatchLink, ProviderMatchLineupObservation,
    ProviderMatchStatisticsObservation,
)
from provider_data.services.multisource_match_center import (
    VERSION, lineup_rows, statistics_rows,
)


def _validate_existing(row, *, now):
    """Only already-verified source bytes that reproduce exactly, never fuzzy."""
    if row.provider != "bsd_football" or row.data_type not in ("statistics", "lineups"):
        return "wrong_kind"
    data = row.data
    source = data.get("_source") if isinstance(data, dict) else None
    if not isinstance(source, dict) or source.get("normalizer") != VERSION:
        return "unrecognized_origin"
    if (source.get("provider") != "bsd_football"
            or type(source.get("snapshot_id")) is not int
            or not str(source.get("external_match_id") or "").strip()
            or not isinstance(source.get("source_normalizer"), str)):
        return "invalid_provenance"

    model = (
        ProviderMatchStatisticsObservation if row.data_type == "statistics"
        else ProviderMatchLineupObservation
    )
    obs = model.objects.filter(
        snapshot_id=source["snapshot_id"],
        provider__slug="bsd_football",
        match_id=row.match_id,
        external_match_id=source["external_match_id"],
    ).select_related("snapshot", "provider", "match",
                     "match__home_team", "match__away_team").first()
    if obs is None:
        return "no_exact_typed_source"
    snap = obs.snapshot
    match = obs.match
    stamp = parse_datetime(str(source.get("snapshot_fetched_at") or ""))
    if (source["source_normalizer"] != obs.normalization_version
            or snap.provider_id != obs.provider_id
            or snap.external_match_id != obs.external_match_id
            or snap.semantic_status != "success"
            or stamp is None or timezone.is_naive(stamp)
            or stamp != snap.fetched_at
            or stamp < match.start_timestamp or stamp > now
            or match.status != "finished"):
        return "time_or_source_conflict"
    if not ProviderMatchLink.objects.filter(
        provider_id=obs.provider_id, match_id=match.pk,
        external_match_id=obs.external_match_id,
        is_safe=True, is_verified=True,
        source_kickoff__gte=match.start_timestamp - timedelta(minutes=5),
        source_kickoff__lte=match.start_timestamp + timedelta(minutes=5),
    ).exists():
        return "identity_blocked"
    response = (
        statistics_rows(obs, match) if row.data_type == "statistics"
        else lineup_rows(obs, match)
    )
    if not response or data.get("response") != response:
        return "content_not_reproducible"
    if row.data_type == "statistics" and obs.available_pair_count < 2:
        return "insufficient_statistics"
    if row.data_type == "lineups" and (
        not 7 <= obs.home_starter_count <= 11
        or not 7 <= obs.away_starter_count <= 11
    ):
        return "incomplete_lineup"
    # Even a perfectly reproducible old snapshot may conflict with a later
    # confirmed archive receipt. Never silently prefer either version.
    archive = model.objects.filter(
        match_id=match.pk, provider_id=obs.provider_id,
        external_match_id=obs.external_match_id,
        snapshot__collector_version=SOURCE_VERSION,
        snapshot__semantic_status="success",
        snapshot__fetched_at__gte=match.start_timestamp,
        snapshot__fetched_at__lte=now,
    ).select_related("snapshot").order_by(
        "-snapshot__fetched_at", "-pk"
    ).first()
    if archive is None:
        return "archive_not_correlated"
    other = (statistics_rows(archive, match)
             if row.data_type == "statistics"
             else lineup_rows(archive, match))
    if not other:
        return "archive_content_incomplete"
    if row.data_type == "statistics":
        shared = 0
        for original_side, archive_side in zip(response, other):
            old_fields = {
                metric["type"]: metric["value"]
                for metric in original_side["statistics"]
            }
            new_fields = {
                metric["type"]: metric["value"]
                for metric in archive_side["statistics"]
            }
            for metric in old_fields.keys() & new_fields.keys():
                shared += 1
                if old_fields[metric] != new_fields[metric]:
                    return "archive_stat_conflict"
        if shared < 2:
            return "archive_no_shared_metrics"
    else:
        for old_side, new_side in zip(response, other):
            old_formation = old_side.get("formation")
            new_formation = new_side.get("formation")
            if old_formation and new_formation and old_formation != new_formation:
                return "archive_formation_conflict"
            old_starters = {
                (p["player"]["name"].strip().casefold(), p["player"].get("number"))
                for p in old_side.get("startXI", [])
            }
            new_starters = {
                (p["player"]["name"].strip().casefold(), p["player"].get("number"))
                for p in new_side.get("startXI", [])
            }
            if old_starters != new_starters:
                return "archive_xi_conflict"
    return "verified"


def preview_verified_existing(*, days=365, after_match_id=0, limit=100, now=None):
    if (type(days) is not int or not 1 <= days <= 365
            or type(limit) is not int or not 1 <= limit <= 100
            or type(after_match_id) is not int or after_match_id < 0):
        raise ValueError("days=1..365, limit=1..100, after-match-id >=0")
    now = now or timezone.now()
    ids, next_cursor, excluded = eligible_bsd_history(
        now=now, days=days, after_match_id=after_match_id, limit=limit,
    )
    counts = Counter()
    counts["selected_matches"] = len(ids)
    counts["excluded_non_public_season"] = excluded
    counts["next_after_match_id"] = next_cursor
    counts["http"] = 0
    if not ids:
        return [], dict(counts)

    archived = set()
    for model, kind in (
        (ProviderMatchStatisticsObservation, "statistics"),
        (ProviderMatchLineupObservation, "lineups"),
    ):
        archived.update(
            (mid, kind, sid) for mid, sid in model.objects.filter(
                provider__slug="bsd_football", match_id__in=ids,
                snapshot__collector_version=SOURCE_VERSION,
            ).values_list("match_id", "snapshot_id")
        )
    eligible_rows = []
    for row in RawMatchData.objects.filter(
        match_id__in=ids, provider="bsd_football",
        data_type__in=("statistics", "lineups"),
    ).select_related("match").order_by("match_id", "data_type"):
        origin = (row.data or {}).get("_source") if isinstance(row.data, dict) else {}
        sid = origin.get("snapshot_id") if isinstance(origin, dict) else None
        if (row.match_id, row.data_type, sid) in archived:
            counts["already_archive_delivered"] += 1
            continue
        reason = _validate_existing(row, now=now)
        counts[reason] += 1
        if reason == "verified":
            eligible_rows.append(row)
    counts["verified_matches"] = len({r.match_id for r in eligible_rows})
    counts["verified_raw"] = len(eligible_rows)
    return eligible_rows, dict(sorted(counts.items()))


class Command(BaseCommand):
    help = "Create-only v5 delta of exactly proven existing historical BSD RAW, HTTP=0."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--output")
        parser.add_argument("--days", type=int, default=365)
        parser.add_argument("--after-match-id", type=int, default=0)
        parser.add_argument("--limit", type=int, default=100)

    def handle(self, *args, **options):
        if options["apply"] != bool(options["output"]):
            raise CommandError("--apply and --output must be used together")
        try:
            rows, result = preview_verified_existing(
                days=options["days"], limit=options["limit"],
                after_match_id=options["after_match_id"],
            )
        except ValueError as exc:
            raise CommandError(str(exc)) from exc
        if not options["apply"]:
            self.stdout.write("BSD EXISTING VERIFIED PREVIEW: " +
                              json.dumps(result, sort_keys=True))
            return
        if not rows:
            raise CommandError("No independently reproducible existing BSD facts")
        match_ids = sorted({row.match_id for row in rows})
        now = timezone.now()
        payload = build_live_delta_payload(
            now=now, since=now - timedelta(minutes=1),
            explicit_match_ids=match_ids, max_matches=100,
        )
        proven_ids = {row.pk for row in rows}
        section = payload["sections"]["football.RawMatchData"]
        section["rows"] = [
            row for row in section["rows"] if row["id"] in proven_ids
        ]
        if len(section["rows"]) != len(proven_ids):
            raise CommandError("Product export dropped proven BSD RAW rows")
        # A preview/apply never alters the existing local RAW or identity.
        write_product_payload(payload, options["output"])
        result["output"] = options["output"]
        result["exported_matches"] = len(match_ids)
        result["exported_raw"] = len(section["rows"])
        self.stdout.write("BSD EXISTING VERIFIED EXPORT: " +
                          json.dumps(result, sort_keys=True))
