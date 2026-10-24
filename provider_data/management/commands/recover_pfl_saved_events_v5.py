"""Recover only missing official PFL event timelines from immutable saved RAW.

HTTP=0. Does not change fixture identity, team data, native provider RAW or
existing PFL v1-v4 event rows. Emit an exact-match product delta only for newly
verified timelines, with all other product delivery unchanged.
"""
from __future__ import annotations

import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from football.models import RawMatchData
from provider_data.models import ProviderMatchLink, ProviderRawSnapshot
from provider_data.services.pfl_postmatch_protocol import VERSION as PRINT_VERSION
from provider_data.services.pfl_postmatch_events import VERSION as EVENTS_VERSION
from provider_data.management.commands.project_pfl_postmatch_events import project_events
from provider_data.management.commands.run_pfl_postmatch_coverage import (
    _export_delta, MAX_SPOOL,
)


def recover(*, apply=False, output_dir=None, limit=100):
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("PFL saved recovery limit must be 1..100")
    if apply:
        if not output_dir:
            raise ValueError("Applied recovery requires Product Sync output directory")
        target = Path(output_dir)
        if not target.is_absolute() or target.is_symlink():
            raise ValueError("Unsafe Product Sync spool path")
        target.mkdir(mode=0o700, parents=True, exist_ok=True)
        if len(list(target.glob("pfl-*.json.gz"))) >= MAX_SPOOL:
            raise RuntimeError("PFL outbox at backpressure ceiling")

    finished = set(RawMatchData.objects.filter(
        provider="pfl_official", data_type="event",
    ).values_list("match_id", flat=True))
    with_lineups = set(RawMatchData.objects.filter(
        provider="pfl_official", data_type="lineups",
    ).values_list("match_id", flat=True))
    targets = with_lineups - finished
    links = list(ProviderMatchLink.objects.filter(
        provider__slug="pfl_official", match_id__in=targets,
    ).order_by("match_id", "pk").values_list("external_match_id", "match_id"))
    source_ids = set(ProviderRawSnapshot.objects.filter(
        provider__slug="pfl_official",
        collector_version=PRINT_VERSION, semantic_status="success",
        http_status=200, endpoint__startswith="/game/index/",
        external_match_id__in=[x[0] for x in links],
    ).values_list("external_match_id", flat=True))
    backlog = [
        (native, mid) for native, mid in links
        if native in source_ids and native.isdecimal() and not native.startswith("0")
    ][:limit]
    result = {
        "mode": "APPLY" if apply else "PREVIEW",
        "missing_events": len(targets), "source_present": len(backlog),
        "scanned": 0, "ready": 0, "saved": 0, "blocked": 0,
        "http": 0, "delta_packages": [], "recovered_match_ids": [],
        "unresolved_native_ids": [],
    }
    for start in range(0, len(backlog), 2):
        pairs = backlog[start:start + 2]
        ids = [native for native, _ in pairs]
        batch = project_events(
            apply=apply, limit=len(ids), native_match_ids=ids,
        )
        result["scanned"] += len(ids)
        result["ready"] += batch["ready"]
        result["saved"] += batch["saved"]
        result["blocked"] += batch["blocked"]
        if apply:
            written = set(RawMatchData.objects.filter(
                provider="pfl_official", data_type="event",
                match_id__in=[mid for _, mid in pairs],
                data___source__source_normalizer=EVENTS_VERSION,
            ).values_list("match_id", flat=True)) - finished
            if written:
                order = [mid for _, mid in pairs if mid in written]
                output = _export_delta(order, output_dir)
                result["delta_packages"].append(output)
                result["recovered_match_ids"].extend(order)
            result["unresolved_native_ids"].extend(
                native for native, mid in pairs if mid not in written
            )
    return result


class Command(BaseCommand):
    help = "Official PFL saved index RAW -> missing Match Center events, HTTP=0"

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--output-dir")
        parser.add_argument("--limit", type=int, default=100)

    def handle(self, *args, **opts):
        try:
            result = recover(
                apply=opts["apply"], output_dir=opts["output_dir"],
                limit=opts["limit"],
            )
        except (ValueError, RuntimeError) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(
            "PFL SAVED V5 RECOVERY: " + json.dumps(result, ensure_ascii=False)
        )
