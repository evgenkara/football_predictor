"""Export existing, reproducible official PFL First/Second League Match Center facts.

Offline only: re-parse immutable stored official print/index HTML and verify
that each already-typed response is byte-for-byte equivalent to the parser
output. Send no RAW HTML, touch no VPS, fixture, model or collector quota.
"""
from __future__ import annotations

import json
from collections import Counter
from datetime import timedelta
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db.models import Exists, OuterRef
from django.utils import timezone

from football.models import RawMatchData
from predictions.services.product_sync import (
    build_live_delta_payload, import_product_payload, write_product_payload,
)
from provider_data.management.commands.run_pfl_postmatch_coverage import league_kind
from provider_data.models import ProviderMatchLink, ProviderRawSnapshot
from provider_data.services.pfl_postmatch_protocol import (
    VERSION as PRINT_VERSION, match_lineup_response, verified_finished_link,
)
from provider_data.services.pfl_postmatch_events import (
    VERSION as EVENTS_VERSION, match_event_response,
)

NORMALIZER = "verified_multisource_match_center_v1"
EVENT_VERSIONS = frozenset(
    "pfl_postmatch_timeline_v" + str(i) for i in range(1, 8)
)


def _stored_snapshot(link, snapshot_id, *, endpoint, now):
    if type(snapshot_id) is not int or snapshot_id <= 0:
        return None
    snap = ProviderRawSnapshot.objects.filter(
        pk=snapshot_id, provider_id=link.provider_id,
        external_match_id=link.external_match_id,
        endpoint=endpoint, collector_version=PRINT_VERSION,
        semantic_status="success", http_status=200,
        fetched_at__gte=link.match.start_timestamp,
        fetched_at__lte=now,
    ).first()
    if snap is None or not isinstance(snap.payload, dict):
        return None
    if not isinstance(snap.payload.get("html"), str):
        return None
    return snap


def _reproduce(link, row, *, now):
    """Return proven data type, or None; never trust typed JSON alone."""
    if row.match_id != link.match_id or row.provider != "pfl_official":
        return None
    if row.data_type not in ("lineups", "event"):
        return None
    content = row.data if isinstance(row.data, dict) else {}
    source = content.get("_source")
    if not isinstance(source, dict):
        return None
    if (source.get("provider") != "pfl_official"
            or source.get("external_match_id") != link.external_match_id
            or source.get("normalizer") != NORMALIZER):
        return None

    native = link.external_match_id
    if row.data_type == "lineups":
        if source.get("source_normalizer") != PRINT_VERSION:
            return None
        snapshot = _stored_snapshot(
            link, source.get("snapshot_id"),
            endpoint=f"/game/print/{native}", now=now,
        )
        if snapshot is None or source.get("snapshot_fetched_at") != snapshot.fetched_at.isoformat():
            return None
        try:
            reconstructed = match_lineup_response(link, snapshot.payload["html"])
        except (ValueError, TypeError, KeyError):
            return None
    else:
        if source.get("source_normalizer") not in EVENT_VERSIONS:
            return None
        timeline = _stored_snapshot(
            link, source.get("snapshot_id"),
            endpoint=f"/game/index/{native}", now=now,
        )
        printable = _stored_snapshot(
            link, source.get("print_snapshot_id"),
            endpoint=f"/game/print/{native}", now=now,
        )
        if (timeline is None or printable is None
                or source.get("snapshot_fetched_at") != timeline.fetched_at.isoformat()):
            return None
        try:
            xi = match_lineup_response(link, printable.payload["html"])
            reconstructed = match_event_response(
                link, timeline.payload["html"], xi,
            )
        except (ValueError, TypeError, KeyError, IndexError):
            return None

    if not reconstructed or reconstructed != content.get("response"):
        return None
    return row.data_type


def select_verified_protocols(*, after_match_id=0, limit=100, now=None):
    if type(after_match_id) is not int or after_match_id < 0:
        raise ValueError("after_match_id must be nonnegative")
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("limit must be 1..100")
    now = now or timezone.now()
    report = Counter(scanned=0, matches_ready=0, lineups_ready=0,
                     events_ready=0, blocked=0, other_league=0)
    # Select already-typed PFL fixtures *before* taking the page.
    # A long archive of fixture identities with no protocol must not
    # starve the eligible delivery queue.
    typed = RawMatchData.objects.filter(
        match_id=OuterRef("match_id"), provider="pfl_official",
        data_type__in=("lineups", "event"),
    )
    links = list(ProviderMatchLink.objects.filter(
        provider__slug="pfl_official", match_id__gt=after_match_id,
        match__status="finished", is_safe=True,
    ).alias(_has_typed_pfl=Exists(typed)).filter(
        _has_typed_pfl=True,
    ).select_related(
        "provider", "match", "match__tournament",
        "match__home_team", "match__away_team",
    ).order_by("match_id", "pk")[:limit])

    report["scanned"] = len(links)
    report["next_after_match_id"] = links[-1].match_id if links else after_match_id
    selected = {}
    for link in links:
        if league_kind(link.match.tournament) not in ("first", "second"):
            report["other_league"] += 1
            continue
        if not verified_finished_link(link):
            report["blocked"] += 1
            continue
        ids = []
        for row in RawMatchData.objects.filter(
            match_id=link.match_id, provider="pfl_official",
            data_type__in=("lineups", "event"),
        ):
            proven = _reproduce(link, row, now=now)
            if proven:
                # RawMatchData uses singular "event"; the public delivery
                # counter is deliberately plural "events_ready".
                counter = "events_ready" if proven == "event" else "lineups_ready"
                report[counter] += 1
                ids.append(row.pk)
            else:
                report["invalid_typed_source"] += 1
        if ids:
            if link.match_id in selected:
                raise ValueError("Duplicate canonical PFL fixture in selected page")
            selected[link.match_id] = ids
            report["matches_ready"] += 1

    report["http"] = 0
    report["model_promotions"] = 0
    return selected, dict(sorted(report.items()))


def export_verified_protocols(*, after_match_id=0, limit=100, apply=False,
                              output=None, now=None):
    if apply and not output:
        raise ValueError("--apply requires --output")
    if not apply and output:
        raise ValueError("--output requires --apply")
    if output:
        destination = Path(output)
        if (not destination.is_absolute()
                or destination.suffixes[-2:] != [".json", ".gz"]
                or destination.exists() or destination.is_symlink()):
            raise ValueError("Output must be a new absolute .json.gz path")
    now = now or timezone.now()
    chosen, report = select_verified_protocols(
        after_match_id=after_match_id, limit=limit, now=now,
    )
    report["mode"] = "APPLY" if apply else "PREVIEW"
    report["exported_matches"] = 0
    report["exported_raw"] = 0
    if not apply or not chosen:
        return report

    payload = build_live_delta_payload(
        now=now, since=now - timedelta(seconds=1),
        explicit_match_ids=list(chosen), max_matches=100,
    )
    allowed = {pk for ids in chosen.values() for pk in ids}
    section = payload["sections"]["football.RawMatchData"]
    section["rows"] = [
        row for row in section["rows"]
        if row["id"] in allowed
        and row["provider"] == "pfl_official"
        and row["data_type"] in ("lineups", "event")
    ]
    if {row["id"] for row in section["rows"]} != allowed:
        raise ValueError("Missing eligible verified PFL RAW in Product Sync")
    # Avoid unrelated standings or auxiliary data in the manual repair package.
    payload["sections"]["football.TournamentStandings"]["rows"] = []
    payload["kind"] = "pfl_official_verified_protocols_delta_v1"

    # Before writing, confirm the existing v5 importer accepts the package.
    import_product_payload(payload, dry_run=True)
    write_product_payload(payload, output)
    report["exported_matches"] = len(chosen)
    report["exported_raw"] = len(allowed)
    report["output"] = str(output)
    return report


class Command(BaseCommand):
    help = "Verified saved PFL First/Second protocols -> local Product Sync v5, HTTP=0"

    def add_arguments(self, parser):
        parser.add_argument("--after-match-id", type=int, default=0)
        parser.add_argument("--limit", type=int, default=100)
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--output")

    def handle(self, *args, **options):
        try:
            report = export_verified_protocols(
                after_match_id=options["after_match_id"],
                limit=options["limit"], apply=options["apply"],
                output=options["output"],
            )
        except (ValueError, RuntimeError) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(
            "PFL VERIFIED STORED DELIVERY: " +
            json.dumps(report, ensure_ascii=False, sort_keys=True)
        )
        self.stdout.write(
            "PROVIDER_HTTP=0 MODEL_PROMOTIONS=0 VPS=UNTOUCHED"
        )
