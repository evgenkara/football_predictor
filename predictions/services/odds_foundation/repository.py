"""Django ORM boundary for existing, non-destructive odds storage."""

from __future__ import annotations

from django.db import connection

from .domain import CanonicalQuote, MarketId, QuoteStatus, SelectionId
from .identity import direct_identity
from .providers import api_football_quotes
from .providers import beton_altenar_quotes
from .identity import from_beton_safe_resolution
from .taxonomy import canonical_total_market


class DjangoOddsRepository:
    def preload(self, fixture_ids):
        """Bulk-load a fixture universe for audit commands (no provider calls)."""
        from predictions.models import ApiFootballOddsSnapshot

        ids = tuple(fixture_ids)
        quotes = []
        for snapshot in ApiFootballOddsSnapshot.objects.filter(match_id__in=ids):
            quotes.extend(api_football_quotes(
                fixture_id=snapshot.match_id,
                provider_fixture_id=str(snapshot.fixture_id),
                kickoff_at=snapshot.kickoff,
                captured_at=snapshot.captured_at,
                raw_data=snapshot.raw_data,
                snapshot_id=snapshot.pk,
            ))
        if "predictions_canonicaloddsquote" in connection.introspection.table_names():
            from predictions.models import CanonicalOddsQuote
            rows = CanonicalOddsQuote.objects.filter(match_id__in=ids).select_related(
                "match", "oddspapi_snapshot",
            )
            quotes.extend(filter(None, (self._canonical_row_to_quote(row) for row in rows)))
        return InMemoryOddsRepository(quotes)

    def quotes_for_fixture(self, fixture_id):
        from predictions.models import ApiFootballOddsSnapshot

        quotes = []
        for snapshot in ApiFootballOddsSnapshot.objects.filter(match_id=fixture_id):
            quotes.extend(api_football_quotes(
                fixture_id=fixture_id,
                provider_fixture_id=str(snapshot.fixture_id),
                kickoff_at=snapshot.kickoff,
                captured_at=snapshot.captured_at,
                raw_data=snapshot.raw_data,
                snapshot_id=snapshot.pk,
            ))
        # The OddsPapi canonical experiment is optional/uncommitted in some
        # deployments. Introspection avoids coupling the foundation to it.
        if "predictions_canonicaloddsquote" in connection.introspection.table_names():
            quotes.extend(self._existing_canonical_quotes(fixture_id))
        return tuple(quotes)

    @staticmethod
    def _existing_canonical_quotes(fixture_id):
        from predictions.models import CanonicalOddsQuote

        rows = CanonicalOddsQuote.objects.filter(match_id=fixture_id).select_related(
            "match", "oddspapi_snapshot",
        )
        return list(filter(None, (DjangoOddsRepository._canonical_row_to_quote(row) for row in rows)))

    @staticmethod
    def _canonical_row_to_quote(row):
        market = None
        line = float(row.line) if row.line is not None else None

        if row.market_family == "RESULT_1X2":
            market = MarketId.MATCH_WINNER_1X2
        elif row.market_family == "BTTS":
            market = MarketId.BTTS
        elif row.market_family == "DOUBLE_CHANCE":
            market = MarketId.DOUBLE_CHANCE
        elif row.market_family == "TOTALS" and line is not None:
            market = canonical_total_market(line)
        elif row.market_family == "ASIAN_HANDICAP":
            market = MarketId.ASIAN_HANDICAP

        if market is None:
            return None

        source_event_id = row.source_event_id

        # Backwards compatibility for the 91k+ existing OddsPapi rows.
        if (
            not source_event_id
            and row.oddspapi_snapshot_id
        ):
            source_event_id = str(
                row.oddspapi_snapshot.fixture_id
            )

        if not source_event_id:
            source_event_id = (
                f"{row.provider}:{row.match_id}"
            )

        provenance = dict(
            row.source_provenance or {}
        )

        provenance.update({
            "model": "predictions.CanonicalOddsQuote",
            "quote_id": row.pk,
            "source_snapshot_key": row.source_snapshot_key,
            "oddspapi_snapshot_id": row.oddspapi_snapshot_id,
            "normalizer_version": row.normalizer_version,
        })

        try:
            return CanonicalQuote(
                fixture_id=row.match_id,
                market=market,
                selection=SelectionId(row.selection),
                line=line,
                decimal_odds=float(row.decimal_odds),
                provider=str(row.provider),
                bookmaker=row.bookmaker or None,
                captured_at=row.captured_at,
                kickoff_at=row.match.start_timestamp,
                status=QuoteStatus.ACTIVE,
                provider_event_id=source_event_id,
                provider_market_id=row.source_market_id,
                provider_selection_id=row.selection,
                identity=direct_identity(
                    row.match_id,
                    source_event_id,
                ),
                raw_provenance=provenance,
            )
        except ValueError:
            return None


class InMemoryOddsRepository:
    def __init__(self, quotes=()):
        self.quotes = tuple(quotes)
        by_fixture = {}
        for quote in self.quotes:
            by_fixture.setdefault(quote.fixture_id, []).append(quote)
        self._by_fixture = {
            fixture_id: tuple(rows) for fixture_id, rows in by_fixture.items()
        }

    def quotes_for_fixture(self, fixture_id):
        return self._by_fixture.get(fixture_id, ())


def load_beton_quotes_for_date(target_date, history_root="cache/beton_altenar/history"):
    """Load reproducible BETON evidence only when its frozen API context is valid."""
    from data_collector.beton_altenar.api_context import (
        ApiContextStatus,
        fixtures_from_api_context,
        load_snapshot_api_context,
    )
    from data_collector.beton_altenar.longitudinal import discover_snapshots
    from data_collector.beton_altenar.longitudinal_coverage import canonical_daily_snapshots
    from data_collector.beton_altenar.parser import BetonAltenarParser
    from data_collector.beton_altenar.safe_resolution import resolve_safe_fixtures
    from django.conf import settings
    from zoneinfo import ZoneInfo

    snapshot = next(
        (row for row in canonical_daily_snapshots(discover_snapshots(history_root)) if row.local_date == target_date),
        None,
    )
    if snapshot is None:
        return (), {"status": "NO_SNAPSHOT", "events": 0, "safe_matches": 0, "quotes": 0}
    context = load_snapshot_api_context(snapshot)
    if context.status is not ApiContextStatus.AVAILABLE_VALID:
        return (), {
            "status": str(context.status),
            "reason": context.reason,
            "events": 0,
            "safe_matches": 0,
            "quotes": 0,
        }
    local_zone = ZoneInfo(settings.TIME_ZONE)
    events = tuple(
        event for event in BetonAltenarParser().normalize_response(snapshot.payload).events
        if event.kickoff is None or event.kickoff.astimezone(local_zone).date() == target_date
    )
    run = resolve_safe_fixtures(list(events), fixtures_from_api_context(context))
    by_event = {event.source_event_id: event for event in events}
    quotes = []
    safe_matches = 0
    for resolution in run.resolutions:
        identity = from_beton_safe_resolution(resolution)
        if identity.is_safe:
            safe_matches += 1
        event = by_event.get(resolution.source_event_id)
        if event is not None:
            quotes.extend(beton_altenar_quotes(
                event=event,
                captured_at=snapshot.captured_at,
                identity=identity,
            ))
    return tuple(quotes), {
        "status": "AVAILABLE_VALID",
        "snapshot": str(snapshot.metadata_path),
        "events": len(events),
        "safe_matches": safe_matches,
        "quotes": len(quotes),
    }
