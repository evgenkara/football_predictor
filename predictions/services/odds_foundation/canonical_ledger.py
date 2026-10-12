from __future__ import annotations

from pathlib import Path

from predictions.models import (
    ApiFootballOddsSnapshot,
    CanonicalOddsQuote,
)

from .domain import QuoteStatus
from .identity import from_beton_safe_resolution
from .providers import (
    api_football_quotes,
    beton_altenar_quotes,
)


NORMALIZERS = {
    "api_football": "api_football_canonical_v1",
    "beton_altenar": "beton_altenar_canonical_v1",
}


def _value(value):
    return getattr(value, "value", value)


def _fixtures_in_any_event_window(events, fixtures):
    """
    Semantics-preserving prefilter for BETON safe resolution.

    Every current resolution layer rejects fixture candidates farther than
    BetonFixtureMatcher.MAX_DELTA_SECONDS from the event kickoff. Therefore
    fixtures outside that window for ALL events can never affect a result.
    """
    from bisect import bisect_left

    from data_collector.beton_altenar.matcher import (
        BetonFixtureMatcher,
    )

    event_times = sorted(
        event.kickoff.timestamp()
        for event in events
        if event.kickoff is not None
        and event.kickoff.tzinfo is not None
    )

    if not event_times:
        return []

    max_delta = (
        BetonFixtureMatcher.MAX_DELTA_SECONDS
    )

    result = []

    for fixture in fixtures:
        kickoff = fixture.kickoff

        if (
            kickoff is None
            or kickoff.tzinfo is None
        ):
            continue

        ts = kickoff.timestamp()
        pos = bisect_left(
            event_times,
            ts,
        )

        relevant = False

        if pos < len(event_times):
            relevant = (
                abs(event_times[pos] - ts)
                <= max_delta
            )

        if (
            not relevant
            and pos > 0
        ):
            relevant = (
                abs(event_times[pos - 1] - ts)
                <= max_delta
            )

        if relevant:
            result.append(fixture)

    return result


def _canonical_db_semantics(quote):
    """
    Convert the shared Odds Foundation CanonicalQuote into the existing
    CanonicalOddsQuote DB taxonomy.

    v1 intentionally materializes the core predictor markets only.
    """
    selection = str(_value(quote.selection))
    line = (
        float(quote.line)
        if quote.line is not None
        else None
    )

    market_token = str(
        _value(quote.market)
    ).upper()

    # Never silently misclassify specialist markets.
    if any(
        token in market_token
        for token in (
            "CORNER",
            "YELLOW",
            "CARD",
            "TEAM_TOTAL",
        )
    ):
        return None

    if (
        selection in {"HOME", "DRAW", "AWAY"}
        and line is None
    ):
        family = "RESULT_1X2"

    elif (
        selection in {"YES", "NO"}
        and line is None
    ):
        family = "BTTS"

    elif (
        selection
        in {
            "HOME_DRAW",
            "DRAW_AWAY",
            "HOME_AWAY",
        }
        and line is None
    ):
        family = "DOUBLE_CHANCE"

    elif (
        selection in {"OVER", "UNDER"}
        and line is not None
    ):
        family = "TOTALS"

    elif (
        selection in {"HOME", "AWAY"}
        and line is not None
    ):
        family = "ASIAN_HANDICAP"

    else:
        return None

    # Predictor Core v1.
    #
    # Raw provider receipts remain immutable and complete. The materialized
    # ledger intentionally stores only markets currently used by the unified
    # selector / value research:
    #
    #   1X2
    #   BTTS
    #   O/U 2.5
    #
    # Other markets can always be rebuilt later from the raw receipts.
    if family not in {
        "RESULT_1X2",
        "BTTS",
        "TOTALS",
    }:
        return None

    if (
        family == "TOTALS"
        and (
            line is None
            or abs(line - 2.5) > 1e-9
        )
    ):
        return None

    return {
        "period": "FULL_TIME",
        "market_family": family,
        "team_scope": "NONE",
        "line": line,
        "selection": selection,
    }


def _row_from_quote(
    quote,
    *,
    source_snapshot_key,
    source_ref,
    snapshot_label="OBSERVED",
):
    status = _value(
        quote.status
    )

    active = _value(
        QuoteStatus.ACTIVE
    )

    if status != active:
        return None

    semantics = (
        _canonical_db_semantics(
            quote
        )
    )

    if semantics is None:
        return None

    raw = dict(
        quote.raw_provenance
        or {}
    )

    raw["source_ref"] = str(
        source_ref
    )

    return CanonicalOddsQuote(
        match_id=int(
            quote.fixture_id
        ),
        provider=str(
            quote.provider
        ),
        bookmaker=(
            quote.bookmaker
            or str(quote.provider)
        ),
        snapshot_label=snapshot_label,
        decimal_odds=float(
            quote.decimal_odds
        ),
        source_market_id=str(
            quote.provider_market_id
            or ""
        ),
        source_updated_at=None,
        captured_at=quote.captured_at,
        normalizer_version=(
            NORMALIZERS.get(
                str(quote.provider),
                "canonical_ledger_v2",
            )
        ),
        oddspapi_snapshot=None,
        source_snapshot_key=str(
            source_snapshot_key
        ),
        source_event_id=(
            str(
                quote.provider_event_id
            )
            if quote.provider_event_id
            is not None
            else None
        ),
        source_provenance=raw,
        **semantics,
    )


def _flush(buffer, *, dry_run):
    if not buffer:
        return 0

    n = len(buffer)

    if not dry_run:
        CanonicalOddsQuote.objects.bulk_create(
            buffer,
            batch_size=2000,
            ignore_conflicts=True,
        )

    buffer.clear()
    return n


def materialize_api_football(
    *,
    dry_run=False,
    limit=None,
    after_pk=None,
):
    qs = (
        ApiFootballOddsSnapshot.objects
        .order_by("pk")
    )

    if after_pk is not None:
        qs = qs.filter(
            pk__gt=int(after_pk)
        )

    if limit:
        qs = qs[:limit]

    buffer = []
    attempted = 0
    unsupported = 0
    snapshots = 0
    last_snapshot_pk = None

    for snapshot in qs.iterator(
        chunk_size=200
    ):
        snapshots += 1
        last_snapshot_pk = int(
            snapshot.pk
        )

        quotes = api_football_quotes(
            fixture_id=snapshot.match_id,
            provider_fixture_id=str(
                snapshot.fixture_id
            ),
            kickoff_at=snapshot.kickoff,
            captured_at=snapshot.captured_at,
            raw_data=snapshot.raw_data,
            snapshot_id=snapshot.pk,
        )

        key = (
            f"api_football:{snapshot.pk}"
        )

        for quote in quotes:
            row = _row_from_quote(
                quote,
                source_snapshot_key=key,
                source_ref=(
                    "predictions."
                    "ApiFootballOddsSnapshot:"
                    f"{snapshot.pk}"
                ),
            )

            if row is None:
                unsupported += 1
                continue

            buffer.append(row)
            attempted += 1

            if len(buffer) >= 5000:
                _flush(
                    buffer,
                    dry_run=dry_run,
                )

    _flush(
        buffer,
        dry_run=dry_run,
    )

    return {
        "provider": "api_football",
        "snapshots": snapshots,
        "last_snapshot_pk":
            last_snapshot_pk,
        "quotes_attempted": attempted,
        "quotes_skipped": unsupported,
        "ledger_total": (
            CanonicalOddsQuote.objects.filter(
                provider="api_football"
            ).count()
            if not dry_run
            else None
        ),
    }


def materialize_beton(
    *,
    history_root="cache/beton_altenar/history",
    dry_run=False,
    limit=None,
    after_captured_at=None,
    after_metadata_path=None,
):
    from django.conf import settings
    from zoneinfo import ZoneInfo

    from data_collector.beton_altenar.api_context import (
        ApiContextStatus,
        fixtures_from_api_context,
        load_snapshot_api_context,
    )
    from data_collector.beton_altenar.longitudinal import (
        discover_snapshots,
    )
    from data_collector.beton_altenar.parser import (
        BetonAltenarParser,
    )
    from data_collector.beton_altenar.safe_resolution import (
        resolve_safe_fixtures,
    )

    snapshots = list(
        discover_snapshots(history_root)
    )

    snapshots.sort(
        key=lambda row: (
            row.captured_at,
            str(row.metadata_path),
        )
    )

    if after_captured_at is not None:
        watermark = (
            after_captured_at,
            str(
                after_metadata_path
                or ""
            ),
        )

        snapshots = [
            row
            for row in snapshots
            if (
                row.captured_at,
                str(row.metadata_path),
            ) > watermark
        ]

    if limit:
        snapshots = snapshots[:limit]

    local_zone = ZoneInfo(
        settings.TIME_ZONE
    )

    parser = BetonAltenarParser()

    buffer = []
    attempted = 0
    unsupported = 0
    safe_matches = 0
    valid_snapshots = 0
    invalid_context = 0

    resolver_calls = 0
    raw_events = 0
    raw_fixtures = 0
    dated_events = 0
    dated_fixtures = 0
    candidate_pairs = 0
    candidate_pairs_after_time_prune = 0
    time_pruned_fixtures = 0
    days_without_fixtures = 0

    last_snapshot_captured_at = None
    last_snapshot_metadata_path = None

    for snapshot in snapshots:
        # Advance the scan watermark even when this
        # immutable snapshot later yields zero core
        # quotes or has invalid context.
        last_snapshot_captured_at = (
            snapshot.captured_at
        )
        last_snapshot_metadata_path = str(
            snapshot.metadata_path
        )

        context = load_snapshot_api_context(
            snapshot
        )

        if (
            context.status
            is not
            ApiContextStatus.AVAILABLE_VALID
        ):
            invalid_context += 1
            continue

        valid_snapshots += 1

        events = tuple(
            parser
            .normalize_response(
                snapshot.payload
            )
            .events
        )

        fixtures = tuple(
            fixtures_from_api_context(
                context
            )
        )

        raw_events += len(events)
        raw_fixtures += len(fixtures)

        events_by_day = {}
        for event in events:
            if event.kickoff is None:
                continue

            day = (
                event.kickoff
                .astimezone(local_zone)
                .date()
            )

            events_by_day.setdefault(
                day,
                [],
            ).append(event)

            dated_events += 1

        fixtures_by_day = {}
        for fixture in fixtures:
            if fixture.kickoff is None:
                continue

            day = (
                fixture.kickoff
                .astimezone(local_zone)
                .date()
            )

            fixtures_by_day.setdefault(
                day,
                [],
            ).append(fixture)

            dated_fixtures += 1

        snapshot_key = (
            "beton_altenar:"
            + Path(
                snapshot.metadata_path
            ).stem
        )

        for day, day_events in (
            sorted(events_by_day.items())
        ):
            day_fixtures = (
                fixtures_by_day.get(
                    day,
                    [],
                )
            )

            if not day_fixtures:
                days_without_fixtures += 1
                continue

            resolver_calls += 1

            candidate_pairs += (
                len(day_events)
                * len(day_fixtures)
            )

            relevant_fixtures = (
                _fixtures_in_any_event_window(
                    day_events,
                    day_fixtures,
                )
            )

            time_pruned_fixtures += (
                len(day_fixtures)
                - len(relevant_fixtures)
            )

            candidate_pairs_after_time_prune += (
                len(day_events)
                * len(relevant_fixtures)
            )

            resolution_run = (
                resolve_safe_fixtures(
                    list(day_events),
                    relevant_fixtures,
                )
            )

            by_event = {
                event.source_event_id:
                    event
                for event in day_events
            }

            for resolution in (
                resolution_run.resolutions
            ):
                identity = (
                    from_beton_safe_resolution(
                        resolution
                    )
                )

                if not identity.is_safe:
                    continue

                event = by_event.get(
                    resolution.source_event_id
                )

                if event is None:
                    continue

                safe_matches += 1

                quotes = beton_altenar_quotes(
                    event=event,
                    captured_at=snapshot.captured_at,
                    identity=identity,
                )

                for quote in quotes:
                    row = _row_from_quote(
                        quote,
                        source_snapshot_key=snapshot_key,
                        source_ref=snapshot.metadata_path,
                    )

                    if row is None:
                        unsupported += 1
                        continue

                    buffer.append(row)
                    attempted += 1

                    if len(buffer) >= 5000:
                        _flush(
                            buffer,
                            dry_run=dry_run,
                        )

    _flush(
        buffer,
        dry_run=dry_run,
    )

    return {
        "provider": "beton_altenar",
        "snapshots_discovered":
            len(snapshots),

        "last_snapshot_captured_at":
            (
                last_snapshot_captured_at
                .isoformat()
                if last_snapshot_captured_at
                is not None
                else None
            ),

        "last_snapshot_metadata_path":
            last_snapshot_metadata_path,

        "snapshots_valid":
            valid_snapshots,

        "snapshots_invalid_context":
            invalid_context,

        "raw_events":
            raw_events,

        "raw_context_fixtures":
            raw_fixtures,

        "resolver_calls":
            resolver_calls,

        "candidate_pairs_after_date_filter":
            candidate_pairs,

        "candidate_pairs_after_time_prune":
            candidate_pairs_after_time_prune,

        "time_pruned_fixtures":
            time_pruned_fixtures,

        "days_without_fixtures":
            days_without_fixtures,

        "safe_match_states":
            safe_matches,

        "quotes_attempted":
            attempted,

        "quotes_skipped":
            unsupported,

        "ledger_total": (
            CanonicalOddsQuote.objects.filter(
                provider="beton_altenar"
            ).count()
            if not dry_run
            else None
        ),
    }
