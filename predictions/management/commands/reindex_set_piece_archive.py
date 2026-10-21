"""Recover missing full-time corner/yellow archive indexes from SAVED wire receipts.

Only authoritative canonical ExternalMatchId and ExternalTeamId identities.
No upstream HTTP, no changes to raw receipts, no API quota consumption.
Dry-run by default; --apply appends the same native archive projections used
by the PRO count model. Existing observations and other models untouched.

Example:
  python manage.py reindex_set_piece_archive --max-receipts 3000
  python manage.py reindex_set_piece_archive --max-receipts 3000 --apply
"""
from __future__ import annotations

from collections import Counter
from datetime import timedelta
import json

from django.core.management.base import BaseCommand, CommandError
from django.db.models import Exists, OuterRef

from football.models import ExternalMatchId, ExternalTeamId, Match
from provider_data.archive_models import (
    ProviderArchiveEntityObservation, ProviderArchiveReceipt,
)
from provider_data.archive_projection import project_archive_entities
from predictions.services.pro_set_piece_counts import TARGETS, _valid_count
from predictions.services.pro_set_piece_history import (
    FINISHED, load_set_piece_rows, parse_provider_fixture_stats,
)

# Archive wire responses cannot label a final match while it is still live.
# This is a deliberately conservative 3-hour minimum after original kickoff;
# it does NOT claim historical data was available before the match.
MIN_AFTER_KICKOFF = timedelta(hours=3)


def _native_id(value):
    value = str(value or "")
    return value if value.isdigit() and int(value) > 0 else None


def candidates_from_saved_receipts(receipts):
    """Return strictly qualified receipt, fixture pairs and refusal counts."""
    counters = Counter()
    by_native = {}
    for receipt in receipts:
        native_id = _native_id(
            receipt.params.get("fixture")
            if isinstance(receipt.params, dict) else None
        )
        if not native_id:
            counters["bad_request_fixture_id"] += 1
            continue
        by_native.setdefault(native_id, []).append(receipt)

    if not by_native:
        return [], counters

    ids = {
        external_id: match_id
        for external_id, match_id in ExternalMatchId.objects.filter(
            provider="api_football",
            external_id__in=list(by_native),
        ).values_list("external_id", "match_id")
    }

    matches = {
        m.pk: m for m in Match.objects.filter(
            pk__in=list(ids.values()), status__in=FINISHED,
            home_score__isnull=False, away_score__isnull=False,
        ).only("id", "start_timestamp", "home_team_id", "away_team_id")
    }

    team_ids = {p for m in matches.values()
                for p in (m.home_team_id, m.away_team_id)}
    native_teams = dict(ExternalTeamId.objects.filter(
        provider="api_football", team_id__in=team_ids,
    ).values_list("team_id", "external_id"))

    already = set(ProviderArchiveEntityObservation.objects.filter(
        receipt_id__in=[r.pk for r in receipts],
        entity_type="match_statistics",
    ).values_list("receipt_id", flat=True))

    accepted = []
    for native_id, native_receipts in by_native.items():
        match_id = ids.get(native_id)
        match = matches.get(match_id)
        if match is None:
            counters["no_canonical_finished_match"] += len(native_receipts)
            continue
        home_id = _native_id(native_teams.get(match.home_team_id))
        away_id = _native_id(native_teams.get(match.away_team_id))
        if not home_id or not away_id or home_id == away_id:
            counters["no_exact_native_team_ids"] += len(native_receipts)
            continue
        for receipt in native_receipts:
            if receipt.pk in already:
                counters["already_projected"] += 1
                continue
            if receipt.observed_at < match.start_timestamp + MIN_AFTER_KICKOFF:
                counters["not_proven_full_time"] += 1
                continue
            try:
                payload = receipt.json()
            except (ValueError, OSError, EOFError):
                counters["malformed_wire"] += 1
                continue
            values = parse_provider_fixture_stats(
                payload, home_native=home_id, away_native=away_id,
            )
            if values is None or not any(
                _valid_count(values.get(hf), metric=metric)
                and _valid_count(values.get(af), metric=metric)
                for metric, (hf, af, _) in TARGETS.items()
            ):
                counters["missing_or_invalid_stats"] += 1
                continue
            accepted.append((receipt, match, payload))
    return accepted, counters


class Command(BaseCommand):
    help = "Append complete saved API-Football corner/yellow archive indexes, no HTTP."

    def add_arguments(self, parser):
        parser.add_argument("--max-receipts", type=int, default=3000)
        parser.add_argument("--before-receipt-id", type=int, default=0)
        parser.add_argument("--apply", action="store_true")

    def handle(self, *args, **opts):
        limit = opts["max_receipts"]
        before = opts["before_receipt_id"]
        if not 1 <= limit <= 5000 or before < 0:
            raise CommandError("Bounded: --max-receipts 1..5000, before-id >= 0")

        qs = ProviderArchiveReceipt.objects.filter(
            provider__slug="api_football",
            endpoint="/fixtures/statistics", http_status=200,
            payload_json_valid=True, raw_body_size__gt=0,
        )
        if before:
            qs = qs.filter(pk__lt=before)
        # Spend the bounded scan on actual INDEX GAPS rather than the many
        # already-projected recent receipts (FK receipt_id has an index).
        present = ProviderArchiveEntityObservation.objects.filter(
            receipt_id=OuterRef("pk"), entity_type="match_statistics",
        )
        receipts = list(
            qs.annotate(already_indexed=Exists(present))
            .filter(already_indexed=False)
            .select_related("provider").order_by("-pk")[:limit]
        )
        accepted, rejects = candidates_from_saved_receipts(receipts)

        # Metrics are for the exact touched cohort, not the full repository.
        matched_ids = sorted({match.pk for _, match, _ in accepted})
        def usable():
            if not matched_ids:
                return 0
            rows, _ = load_set_piece_rows(
                Match.objects.filter(pk__in=matched_ids).order_by(
                    "-start_timestamp", "-pk",
                ).only("id", "start_timestamp", "tournament_id",
                       "home_team_id", "away_team_id"),
                limit=min(5000, len(matched_ids)),
            )
            return len(rows)

        before_usable = usable()
        projected = 0
        if opts["apply"]:
            for receipt, _, payload in accepted:
                projected += project_archive_entities(receipt, payload)
        after_usable = usable() if opts["apply"] else before_usable

        self.stdout.write(json.dumps({
            "status": "APPLIED" if opts["apply"] else "DRY_RUN",
            "scanned_saved_receipts": len(receipts),
            "next_before_receipt_id": min((r.pk for r in receipts), default=None),
            "qualified_unindexed_receipts": len(accepted),
            "qualified_distinct_matches": len(matched_ids),
            "new_archive_index_rows": projected,
            "usable_matched_before": before_usable,
            "usable_matched_after": after_usable,
            "new_usable_matched": after_usable - before_usable,
            "rejected": dict(sorted(rejects.items())),
            "provider_http": 0, "raw_receipt_writes": 0,
        }, ensure_ascii=False, sort_keys=True))
