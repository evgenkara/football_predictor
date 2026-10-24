"""Explicit one-time official PFL postmatch backfill.

No timer changes. Operates only on independently verified PFL First/Second
links, preserves immutable source RAW, emits exact-match Product Sync deltas.
The manual collector's 128-request/24h cap and 3-second gap are still enforced.
"""
from __future__ import annotations

import json
import time

from django.core.management.base import BaseCommand, CommandError

from provider_data.management.commands.run_pfl_postmatch_coverage import (
    run, select_backlog,
)

MAX_FIXTURES = 80
MAX_REQUESTS_PER_RUN = 120
MAX_BATCHES = 80
GAP_BETWEEN_BATCHES = 3.0


def backfill(*, apply=False, output_dir=None, max_fixtures=MAX_FIXTURES,
             max_http=MAX_REQUESTS_PER_RUN, write=None):
    if type(max_fixtures) is not int or not 1 <= max_fixtures <= MAX_FIXTURES:
        raise ValueError("max_fixtures must be 1..80")
    if type(max_http) is not int or not 1 <= max_http <= MAX_REQUESTS_PER_RUN:
        raise ValueError("max_http must be 1..120")
    if apply and not output_dir:
        raise ValueError("apply requires exact Product Sync outbox path")
    write = write or (lambda record: None)

    _, backlog = select_backlog()
    report = {
        "mode": "APPLY" if apply else "PREVIEW",
        "initial_first": backlog["first_pending"],
        "initial_second": backlog["second_pending"],
        "processed": 0, "attempted_matches": 0, "http": 0,
        "raw": 0, "typed_saved": 0, "blocked": 0,
        "source_semantic_failures": 0,
        "delta_packages": 0, "delta_match_ids": [],
        "stopped_reason": None,
        "unresolved_native_ids": [],
    }
    if not apply:
        return report

    visited = set()
    for batch in range(MAX_BATCHES):
        remaining_matches = max_fixtures - report["attempted_matches"]
        remaining_http = max_http - report["http"]
        if remaining_matches <= 0:
            report["stopped_reason"] = "MAX_FIXTURES"
            break
        if remaining_http <= 0:
            report["stopped_reason"] = "MAX_HTTP_THIS_RUN"
            break

        chosen, _ = select_backlog(
            limit=min(2, remaining_matches), exclude_natives=visited,
        )
        if not chosen:
            report["stopped_reason"] = "NO_OTHER_VERIFIED_ELIGIBLE_MATCHES"
            break

        # Each selected match may require two pages. Keep the stated
        # per-execution cap independently of the rolling 24h provider cap.
        if remaining_http < 4:
            report["stopped_reason"] = "INSUFFICIENT_HTTP_RESERVE_FOR_BATCH"
            break

        # Existing queue function still runs strictly against these exact
        # verified native links; subsequent rediscovery cannot repeat them.
        batch_result = run(
            apply=True, max_matches=len(chosen), league="both",
            output_dir=output_dir, exclude_natives=visited,
            backfill=True,
        )
        selected = batch_result["selected"]
        if not selected:
            report["stopped_reason"] = "SELECTOR_EMPTY"
            break
        assert len(selected) <= 2
        visited.update(selected)
        report["attempted_matches"] += len(selected)
        report["http"] += batch_result["http"]
        report["raw"] += batch_result.get("collector", {}).get("raw", 0)
        report["source_semantic_failures"] += batch_result.get("collector", {}).get("failed", 0)
        report["typed_saved"] += batch_result["saved"]
        report["blocked"] += batch_result["blocked"]
        if batch_result.get("delta_file"):
            report["delta_packages"] += 1
            report["delta_match_ids"].extend(batch_result["delta_matches"])
        # Require both XI and events in each completed match; if unsupported
        # glyphs or missing print data block an entire timeline, do not fake
        # a complete protocol or retry it repeatedly in the same run.
        from football.models import RawMatchData
        for native, canonical_id in zip(
            batch_result["selected"], batch_result["canonical_ids"]
        ):
            types = set(RawMatchData.objects.filter(
                match_id=canonical_id, provider="pfl_official",
                data_type__in=("lineups", "event"),
            ).values_list("data_type", flat=True))
            if types >= {"lineups", "event"}:
                report["processed"] += 1
            else:
                report["unresolved_native_ids"].append(native)
        write({
            "batch": batch + 1, "ids": selected,
            "http": batch_result["http"], "saved": batch_result["saved"],
            "blocked": batch_result["blocked"], "processed": report["processed"],
            "delta_file": batch_result.get("delta_file"),
        })

        collector = batch_result.get("collector", {})
        # A malformed but HTTP-200 print is a source-content failure:
        # quarantine its RAW and continue other verified fixtures.
        # Only a provider/network refusal, fatal HTTP or quota guard
        # stops the one-shot run.
        if collector.get("stopped"):
            report["stopped_reason"] = "PROVIDER_ERROR_OR_QUOTA"
            break
        if (batch_result["http"] == 0
                and collector.get("daily_remaining", 1) == 0):
            report["stopped_reason"] = "ROLLING_24H_HTTP_CAP"
            break
        if batch_result["http"] == 0 and batch_result["saved"] == 0:
            # Unsupported but fully saved RAW may still be visited; continue
            # to remaining fixtures without repeated fetches.
            pass
        if report["http"] >= max_http:
            report["stopped_reason"] = "MAX_HTTP_THIS_RUN"
            break
        if batch_result["http"]:
            # Existing collector already sleeps between its own requests.
            # This separates adjacent batches as well (no concurrency).
            time.sleep(GAP_BETWEEN_BATCHES)
    else:
        report["stopped_reason"] = "MAX_BATCHES"

    report["visited"] = len(visited)
    return report


class Command(BaseCommand):
    help = "One-shot, carefully paced offline-first PFL First/Second League backfill"

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--output-dir")
        parser.add_argument("--max-fixtures", type=int, default=MAX_FIXTURES)
        parser.add_argument("--max-http", type=int, default=MAX_REQUESTS_PER_RUN)

    def handle(self, *args, **opts):
        try:
            result = backfill(
                apply=opts["apply"], output_dir=opts["output_dir"],
                max_fixtures=opts["max_fixtures"], max_http=opts["max_http"],
                write=lambda record: self.stdout.write(
                    "PFL BACKFILL BATCH " + json.dumps(record, ensure_ascii=False)
                ),
            )
        except (RuntimeError, ValueError) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(
            "PFL BACKFILL COMPLETE: " + json.dumps(result, ensure_ascii=False)
        )
