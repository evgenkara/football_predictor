"""Strictly offline comparison of stored API-Football, OddsPapi and BETON odds."""

from __future__ import annotations

import math

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from statistics import mean, median
from typing import Iterable
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from data_collector.api_football.fixture_consistency import (
    FixtureSideConsistency,
    assess_fixture_side_consistency,
    is_direction_sensitive_market,
)
from data_collector.beton_altenar.entity_resolution import candidate_evidence
from data_collector.beton_altenar.api_context import (
    ApiContextStatus,
    fixtures_from_api_context,
    load_snapshot_api_context,
)
from data_collector.beton_altenar.longitudinal import discover_snapshots
from data_collector.beton_altenar.longitudinal_coverage import canonical_daily_snapshots
from data_collector.beton_altenar.matcher import MatchClassification
from data_collector.beton_altenar.parser import BetonAltenarParser
from data_collector.beton_altenar.safe_resolution import resolve_safe_fixtures
from data_collector.beton_altenar.target_coverage import local_day_bounds, market_usability
from data_collector.management.commands.audit_beton_altenar import Command as BetonAuditCommand
from football.models import ExternalProvider, ExternalTeamId
from predictions.models import ApiFootballOddsSnapshot, CanonicalOddsQuote, OddsPapiOddsSnapshot


SOURCE_API = "API"
SOURCE_BETON = "BETON"
SOURCE_ODDSPAPI = "OddsPapi"
SOURCES = (SOURCE_API, SOURCE_ODDSPAPI, SOURCE_BETON)
MARKETS = ("1X2", "TOTALS", "BTTS")
EXPECTED = {
    "1X2": ("HOME", "DRAW", "AWAY"),
    "TOTALS": ("OVER", "UNDER"),
    "BTTS": ("YES", "NO"),
}
PAIR_ORDER = (
    (SOURCE_API, SOURCE_BETON),
    (SOURCE_API, SOURCE_ODDSPAPI),
    (SOURCE_BETON, SOURCE_ODDSPAPI),
)


def parse_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise CommandError(f"Invalid --date value: {value}; expected YYYY-MM-DD") from exc


def _decimal_price(value) -> Decimal | None:
    try:
        price = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return price if price.is_finite() and price > 1 else None


def _canonical_market(family: str, line) -> tuple[str, Decimal | None] | None:
    if family in {"1X2", "RESULT_1X2"} and line is None:
        return "1X2", None
    if family == "BTTS" and line is None:
        return "BTTS", None
    try:
        parsed_line = Decimal(str(line)) if line is not None else None
    except (InvalidOperation, TypeError, ValueError):
        return None
    if family in {"TOTAL", "TOTALS", "TOTAL_GOALS"} and parsed_line == Decimal("2.5"):
        return "TOTALS", Decimal("2.5")
    return None


@dataclass(frozen=True)
class CompleteBook:
    match_id: int
    market_family: str
    line: Decimal | None
    source: str
    source_label: str
    captured_at: datetime
    source_updated_at: datetime | None
    prices: dict[str, Decimal]
    source_updated_at_by_selection: dict[str, datetime | None] | None = None

    @property
    def key(self):
        return self.match_id, self.market_family, self.line

    @property
    def implied(self) -> dict[str, float]:
        return {selection: 1.0 / float(self.prices[selection]) for selection in EXPECTED[self.market_family]}

    @property
    def overround(self) -> float:
        return sum(self.implied.values())

    @property
    def no_vig(self) -> dict[str, float]:
        total = self.overround
        return {selection: probability / total for selection, probability in self.implied.items()}


@dataclass(frozen=True)
class Comparison:
    match_id: int
    market_family: str
    line: Decimal | None
    selection: str
    left_source: str
    right_source: str
    left_label: str
    right_label: str
    left_odds: Decimal
    right_odds: Decimal
    raw_odds_delta: float
    raw_odds_ratio: float
    no_vig_probability_delta_pp: float
    capture_time_delta_seconds: int
    left_captured_at: datetime
    right_captured_at: datetime


def make_complete_book(
    *, match_id: int, market_family: str, line: Decimal | None, source: str,
    source_label: str, captured_at: datetime, source_updated_at: datetime | None,
    prices: dict[str, Decimal],
    source_updated_at_by_selection: dict[str, datetime | None] | None = None,
) -> CompleteBook | None:
    expected = EXPECTED.get(market_family)
    if expected is None or set(prices) != set(expected):
        return None
    clean = {selection: _decimal_price(prices[selection]) for selection in expected}
    if any(value is None for value in clean.values()):
        return None
    return CompleteBook(
        match_id=match_id,
        market_family=market_family,
        line=line,
        source=source,
        source_label=source_label,
        captured_at=captured_at,
        source_updated_at=source_updated_at,
        prices=clean,  # type: ignore[arg-type]
        source_updated_at_by_selection=source_updated_at_by_selection,
    )


def compare_books(left: CompleteBook, right: CompleteBook) -> list[Comparison]:
    """Compare exactly identical canonical books; never bridge different lines."""
    if left.key != right.key:
        return []
    rows = []
    for selection in EXPECTED[left.market_family]:
        left_odds = left.prices[selection]
        right_odds = right.prices[selection]
        rows.append(Comparison(
            match_id=left.match_id,
            market_family=left.market_family,
            line=left.line,
            selection=selection,
            left_source=left.source,
            right_source=right.source,
            left_label=left.source_label,
            right_label=right.source_label,
            left_odds=left_odds,
            right_odds=right_odds,
            raw_odds_delta=float(left_odds - right_odds),
            raw_odds_ratio=float(left_odds / right_odds),
            no_vig_probability_delta_pp=100.0 * (
                left.no_vig[selection] - right.no_vig[selection]
            ),
            # Signed and explicit: right source capture minus left source capture.
            capture_time_delta_seconds=int((right.captured_at - left.captured_at).total_seconds()),
            left_captured_at=left.captured_at,
            right_captured_at=right.captured_at,
        ))
    return rows


def _api_market(bet: dict) -> tuple[str, Decimal | None] | None:
    market_id = str(bet.get("id") or "")
    name = str(bet.get("name") or "")
    if market_id == "1" and name == "Match Winner":
        return "1X2", None
    if market_id == "5" and name == "Goals Over/Under":
        return "TOTALS", Decimal("2.5")
    if market_id == "8" and name == "Both Teams Score":
        return "BTTS", None
    return None


def _api_selection(market: str, value) -> tuple[str, Decimal | None] | None:
    text = str(value or "").strip()
    if market == "1X2":
        selection = {"Home": "HOME", "Draw": "DRAW", "Away": "AWAY"}.get(text)
        return (selection, None) if selection else None
    if market == "BTTS":
        selection = {"Yes": "YES", "No": "NO"}.get(text)
        return (selection, None) if selection else None
    if market == "TOTALS":
        parts = text.split()
        if len(parts) != 2 or parts[0] not in {"Over", "Under"}:
            return None
        try:
            line = Decimal(parts[1])
        except InvalidOperation:
            return None
        return parts[0].upper(), line
    return None


def _response_blocks(raw_data):
    if not isinstance(raw_data, dict):
        return
    pages = raw_data.get("pages", [raw_data])
    if not isinstance(pages, list):
        return
    for page in pages:
        if not isinstance(page, dict):
            continue
        response = page.get("response")
        if not isinstance(response, list):
            continue
        yield from (row for row in response if isinstance(row, dict))


def _is_1xbet(bookmaker: dict) -> bool:
    normalized = "".join(ch for ch in str(bookmaker.get("name") or "").casefold() if ch.isalnum())
    return normalized == "1xbet"


def api_books_from_snapshot(snapshot) -> dict[tuple[int, str, Decimal | None], CompleteBook]:
    """Prefer a named 1xBet complete book, otherwise return a median consensus."""
    candidates: dict[tuple[str, str, Decimal | None], list[dict[str, Decimal]]] = defaultdict(list)
    is_target: dict[str, bool] = {}
    for response in _response_blocks(snapshot.raw_data):
        bookmakers = response.get("bookmakers")
        if not isinstance(bookmakers, list):
            continue
        for bookmaker in bookmakers:
            if not isinstance(bookmaker, dict) or not isinstance(bookmaker.get("bets"), list):
                continue
            identity = str(bookmaker.get("id") or bookmaker.get("name") or "")
            if not identity:
                continue
            is_target[identity] = _is_1xbet(bookmaker)
            for bet in bookmaker["bets"]:
                if not isinstance(bet, dict) or not isinstance(bet.get("values"), list):
                    continue
                canonical = _api_market(bet)
                if canonical is None:
                    continue
                market, line = canonical
                prices: dict[str, Decimal] = {}
                invalid = False
                for raw_value in bet["values"]:
                    if not isinstance(raw_value, dict):
                        invalid = True
                        break
                    selection_line = _api_selection(market, raw_value.get("value"))
                    if selection_line is None:
                        continue
                    selection, actual_line = selection_line
                    if market == "TOTALS" and actual_line != line:
                        continue
                    price = _decimal_price(raw_value.get("odd"))
                    if price is None or selection in prices or raw_value.get("suspended") is True:
                        invalid = True
                        break
                    prices[selection] = price
                if not invalid and set(prices) == set(EXPECTED[market]):
                    candidates[(identity, market, line)].append(prices)

    by_market: dict[tuple[str, Decimal | None], list[tuple[str, dict[str, Decimal]]]] = defaultdict(list)
    for (identity, market, line), books in candidates.items():
        # Duplicate complete markets are ambiguous unless byte-for-byte equivalent.
        distinct = {tuple((side, book[side]) for side in EXPECTED[market]) for book in books}
        if len(distinct) == 1:
            by_market[(market, line)].append((identity, books[0]))

    result = {}
    for (market, line), books in by_market.items():
        target = [row for row in books if is_target.get(row[0])]
        if len(target) == 1:
            prices = target[0][1]
            label = "API_1XBET"
        elif target:
            continue
        else:
            prices = {
                side: Decimal(str(median(float(book[side]) for _identity, book in books)))
                for side in EXPECTED[market]
            }
            label = "API_CONSENSUS"
        book = make_complete_book(
            match_id=snapshot.match_id, market_family=market, line=line,
            source=SOURCE_API, source_label=label, captured_at=snapshot.captured_at,
            source_updated_at=snapshot.source_updated_at, prices=prices,
        )
        if book:
            result[book.key] = book
    return result


def partition_api_books_by_direction_safety(
    books: dict[tuple[int, str, Decimal | None], CompleteBook],
    consistency: FixtureSideConsistency,
) -> tuple[
    dict[tuple[int, str, Decimal | None], CompleteBook],
    dict[tuple[int, str, Decimal | None], CompleteBook],
]:
    """Keep symmetric books while failing closed on unsafe directional books."""
    accepted = {}
    excluded = {}
    for key, book in books.items():
        target = (
            excluded
            if not consistency.is_direction_safe
            and is_direction_sensitive_market(book.market_family, book.prices)
            else accepted
        )
        target[key] = book
    return accepted, excluded


def oddspapi_books(quotes: Iterable) -> dict[tuple[int, str, Decimal | None], CompleteBook]:
    grouped = defaultdict(list)
    for quote in quotes:
        canonical = _canonical_market(quote.market_family, quote.line)
        if canonical is not None and quote.period == "FULL_TIME" and quote.team_scope == "NONE":
            grouped[(quote.match_id, *canonical)].append(quote)
    result = {}
    for (match_id, market, line), rows in grouped.items():
        prices = {}
        invalid = False
        for row in rows:
            if row.selection in prices:
                invalid = True
                break
            prices[row.selection] = row.decimal_odds
        snapshots = {row.oddspapi_snapshot_id for row in rows}
        captures = {row.captured_at for row in rows}
        if invalid or len(snapshots) != 1 or len(captures) != 1:
            continue
        updated = [row.source_updated_at for row in rows if row.source_updated_at is not None]
        book = make_complete_book(
            match_id=match_id, market_family=market, line=line,
            source=SOURCE_ODDSPAPI, source_label=f"OddsPapi/{rows[0].bookmaker}",
            captured_at=rows[0].captured_at,
            source_updated_at=max(updated) if updated else None,
            prices=prices,
            source_updated_at_by_selection={
                row.selection: row.source_updated_at for row in rows
            },
        )
        if book:
            result[book.key] = book
    return result


def beton_books_from_matches(matches, captured_at) -> dict[tuple[int, str, Decimal | None], CompleteBook]:
    candidates = defaultdict(list)
    for match in matches:
        if match.classification != MatchClassification.MATCHED_HIGH_CONFIDENCE or not match.fixture:
            continue
        for market in match.event.markets:
            canonical = _canonical_market(market.market_type, market.line)
            if canonical is None:
                continue
            family, line = canonical
            prices = {}
            invalid = False
            for selection in market.selections:
                if selection.selection not in EXPECTED[family]:
                    continue
                # Deliberately do not use truthiness or the parser's price alone:
                # both activity and a valid decimal price are mandatory.
                if selection.odd_status != 0 or selection.decimal_price is None:
                    continue
                if selection.selection in prices:
                    invalid = True
                    break
                prices[selection.selection] = selection.decimal_price
            if not invalid and set(prices) == set(EXPECTED[family]):
                candidates[(match.fixture.match_id, family, line)].append(prices)
    result = {}
    for (match_id, family, line), books in candidates.items():
        distinct = {tuple((side, book[side]) for side in EXPECTED[family]) for book in books}
        if len(distinct) != 1:
            continue
        book = make_complete_book(
            match_id=match_id, market_family=family, line=line,
            source=SOURCE_BETON, source_label="BETON/Altenar",
            captured_at=captured_at, source_updated_at=None, prices=books[0],
        )
        if book:
            result[book.key] = book
    return result


def _percentile(values: list[float], percentile: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    rank = (len(ordered) - 1) * percentile
    low = math.floor(rank)
    high = math.ceil(rank)
    if low == high:
        return ordered[low]
    return ordered[low] + (ordered[high] - ordered[low]) * (rank - low)


def pairwise_summary(rows: Iterable[Comparison]) -> dict[tuple[str, str, str], dict]:
    grouped = defaultdict(list)
    for row in rows:
        grouped[(row.left_source, row.right_source, row.market_family)].append(row)
    result = {}
    for key, items in grouped.items():
        absolute = [abs(row.no_vig_probability_delta_pp) for row in items]
        result[key] = {
            "common_complete_books": len({(row.match_id, row.market_family, row.line) for row in items}),
            "selections_compared": len(items),
            "mean_abs_no_vig_delta_pp": mean(absolute),
            "median_abs_no_vig_delta_pp": median(absolute),
            "p90_abs_no_vig_delta_pp": _percentile(absolute, 0.9),
            "max_abs_no_vig_delta_pp": max(absolute),
            "mean_raw_odds_ratio": mean(row.raw_odds_ratio for row in items),
        }
    return result


def _fmt_timestamp(value: datetime | None) -> str:
    return value.isoformat() if value is not None else "N/A"


def _market_label(market: str, line: Decimal | None) -> str:
    return f"TOTAL {line}" if market == "TOTALS" else market


def beton_resolution_diagnostic(resolution, captured_at) -> dict:
    """Describe recoveries beyond baseline without selecting a different result."""
    baseline = resolution.baseline_results
    safe_results = resolution.safe_results
    safe_details = resolution.team_report["mode_details"]["safe_resolution"]
    baseline_by_event = {row.event.source_event_id: row for row in baseline}

    safe_by_fixture = {
        row.fixture.match_id: row for row in safe_results
        if row.classification == MatchClassification.MATCHED_HIGH_CONFIDENCE and row.fixture
    }
    baseline_by_fixture = {
        row.fixture.match_id: row for row in baseline
        if row.classification == MatchClassification.MATCHED_HIGH_CONFIDENCE and row.fixture
    }
    safe_ids = set(safe_by_fixture)
    baseline_ids = set(baseline_by_fixture)
    complete_books = beton_books_from_matches(safe_results, captured_at)
    differences = []
    for fixture_id in sorted(safe_ids - baseline_ids):
        safe = safe_by_fixture[fixture_id]
        event = safe.event
        fixture = safe.fixture
        baseline_result = baseline_by_event[event.source_event_id]
        detail = safe_details[event.source_event_id]
        evidence = candidate_evidence(event, fixture)
        usability = market_usability(event)
        differences.append({
            "fixture_id": fixture_id,
            "api_fixture_id": fixture.api_football_fixture_id,
            "api_home": fixture.home_name,
            "api_away": fixture.away_name,
            "beton_event_id": event.source_event_id,
            "beton_home": event.home_name,
            "beton_away": event.away_name,
            "kickoff": event.kickoff,
            "api_kickoff": fixture.kickoff,
            "resolution_classification": safe.classification,
            "resolution_reason": safe.reason,
            "safe_rule": detail["primary_rule"],
            "side_rules": detail["side_rules"],
            "kickoff_delta_seconds": evidence.kickoff_delta_seconds,
            "home_structural_compatible": detail["home"].structural_compatible,
            "away_structural_compatible": detail["away"].structural_compatible,
            "longitudinal_usable_1x2": usability.usable_1x2,
            "cross_source_complete_1x2": (fixture_id, "1X2", None) in complete_books,
            "baseline_classification": baseline_result.classification,
            "baseline_reason": baseline_result.reason,
        })
    return {
        "safe_ids": safe_ids,
        "baseline_ids": baseline_ids,
        "baseline_intersection": safe_ids & baseline_ids,
        "recovered_ids": safe_ids - baseline_ids,
        "baseline_only_ids": baseline_ids - safe_ids,
        "differences": differences,
    }


class Command(BaseCommand):
    help = "Strictly offline, read-only cross-source canonical odds comparison"

    def add_arguments(self, parser):
        parser.add_argument("--date", required=True, type=parse_date, metavar="YYYY-MM-DD")
        parser.add_argument("--examples", type=int, default=20)
        parser.add_argument("--bookmaker", default="1xbet")
        parser.add_argument("--history-root", default="cache/beton_altenar/history")
        parser.add_argument(
            "--allow-legacy-current-db", action="store_true",
            help="Explicitly permit non-reproducible current-DB BETON reconstruction",
        )

    def _section(self, title):
        self.stdout.write(f"\n{title}")

    def handle(self, *args, **options):
        if options["examples"] < 0:
            raise CommandError("--examples must be non-negative")
        target_date = options["date"]
        if isinstance(target_date, str):
            target_date = parse_date(target_date)
        bookmaker = options["bookmaker"].strip().casefold()
        if not bookmaker:
            raise CommandError("--bookmaker must not be empty")
        day_start, day_end = local_day_bounds(target_date, settings.TIME_ZONE)

        try:
            history = discover_snapshots(options["history_root"])
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise CommandError(f"Cannot load BETON history: {exc}") from exc
        beton_snapshot = next(
            (row for row in canonical_daily_snapshots(history) if row.local_date == target_date),
            None,
        )

        api_rows = list(
            ApiFootballOddsSnapshot.objects.filter(
                snapshot_label="T24", available=True,
                kickoff__gte=day_start, kickoff__lt=day_end,
            ).select_related(
                "match__home_team", "match__away_team",
            ).order_by("match_id", "-captured_at", "-pk")
        )
        # The model constraint normally guarantees one T24 row. Fail closed if
        # old/externally loaded data contains duplicates.
        api_counts = Counter(row.match_id for row in api_rows)
        api_rows = [row for row in api_rows if api_counts[row.match_id] == 1]
        api_team_ids = {
            team_id: str(external_id)
            for team_id, external_id in ExternalTeamId.objects.filter(
                provider=ExternalProvider.API_FOOTBALL,
                team_id__in={
                    team_id
                    for snapshot in api_rows
                    for team_id in (
                        snapshot.match.home_team_id,
                        snapshot.match.away_team_id,
                    )
                },
            ).values_list("team_id", "external_id")
        }
        api = {}
        api_directional_excluded = {}
        api_side_consistency = {}
        for snapshot in api_rows:
            consistency = assess_fixture_side_consistency(
                snapshot.match,
                external_team_ids=api_team_ids,
                capture_raw_data=snapshot.raw_data,
            )
            api_side_consistency[snapshot.match_id] = consistency
            accepted, excluded = partition_api_books_by_direction_safety(
                api_books_from_snapshot(snapshot), consistency,
            )
            api.update(accepted)
            api_directional_excluded.update(excluded)

        odd_snapshots = list(
            OddsPapiOddsSnapshot.objects.filter(
                bookmaker__iexact=bookmaker, snapshot_label="T24", available=True,
                kickoff__gte=day_start, kickoff__lt=day_end,
            ).order_by("match_id", "-captured_at", "-pk")
        )
        odd_counts = Counter(row.match_id for row in odd_snapshots)
        odd_snapshots = [row for row in odd_snapshots if odd_counts[row.match_id] == 1]
        quotes = list(
            CanonicalOddsQuote.objects.filter(
                oddspapi_snapshot__in=odd_snapshots,
                provider="oddspapi", bookmaker__iexact=bookmaker,
                snapshot_label="T24", period="FULL_TIME", team_scope="NONE",
            ).select_related("oddspapi_snapshot").order_by("match_id", "market_family", "line", "selection", "pk")
        )
        oddspapi = oddspapi_books(quotes)

        beton = {}
        beton_event_count = 0
        beton_safe_count = None
        beton_fixture_ids = set()
        beton_resolution = None
        beton_context = None
        if beton_snapshot is not None:
            if beton_snapshot.culture != "en-GB":
                raise CommandError(
                    f"Canonical BETON snapshot must use en-GB, got {beton_snapshot.culture!r}"
                )
            parsed = BetonAltenarParser().normalize_response(beton_snapshot.payload)
            zone = ZoneInfo(settings.TIME_ZONE)
            events = [
                event for event in parsed.events
                if event.kickoff is None or event.kickoff.astimezone(zone).date() == target_date
            ]
            beton_context = load_snapshot_api_context(beton_snapshot)
            if beton_context.status == ApiContextStatus.AVAILABLE_VALID:
                fixtures = fixtures_from_api_context(beton_context)
            elif beton_context.status == ApiContextStatus.MISSING_LEGACY:
                if options["allow_legacy_current_db"]:
                    self.stdout.write(self.style.WARNING("NON_REPRODUCIBLE_CURRENT_DB_FALLBACK"))
                    fixtures = BetonAuditCommand()._load_api_fixtures(
                        events, start=day_start, end=day_end,
                    )
                else:
                    fixtures = None
            else:
                raise CommandError(f"API context {beton_context.status}: {beton_context.reason}")
            beton_event_count = len(events)
            if fixtures is not None:
                resolution = resolve_safe_fixtures(events, fixtures)
                matches = resolution.safe_results
                beton_safe_count = sum(
                    row.classification == MatchClassification.MATCHED_HIGH_CONFIDENCE for row in matches
                )
                beton_fixture_ids = {
                    row.fixture.match_id for row in matches
                    if row.classification == MatchClassification.MATCHED_HIGH_CONFIDENCE and row.fixture
                }
                beton = beton_books_from_matches(matches, beton_snapshot.captured_at)
                beton_resolution = beton_resolution_diagnostic(
                    resolution, beton_snapshot.captured_at,
                )

        books_by_source = {SOURCE_API: api, SOURCE_ODDSPAPI: oddspapi, SOURCE_BETON: beton}
        all_keys = set().union(*(set(rows) for rows in books_by_source.values()))
        fixture_sources = defaultdict(set)
        for match_id in {row.match_id for row in api_rows}:
            fixture_sources[match_id].add(SOURCE_API)
        for match_id in {row.match_id for row in odd_snapshots}:
            fixture_sources[match_id].add(SOURCE_ODDSPAPI)
        for match_id in beton_fixture_ids:
            fixture_sources[match_id].add(SOURCE_BETON)

        pair_rows = []
        for left_source, right_source in PAIR_ORDER:
            left, right = books_by_source[left_source], books_by_source[right_source]
            for key in sorted(set(left) & set(right), key=str):
                pair_rows.extend(compare_books(left[key], right[key]))
        unsafe_pair_exclusions = Counter()
        for left_source, right_source in PAIR_ORDER:
            if SOURCE_API not in {left_source, right_source}:
                continue
            other_source = right_source if left_source == SOURCE_API else left_source
            for key in set(api_directional_excluded) & set(books_by_source[other_source]):
                unsafe_pair_exclusions[(left_source, right_source, key[1])] += 1

        self.stdout.write("MAGICSCORE CROSS-SOURCE ODDS AUDIT")
        self.stdout.write(f"local_date: {target_date.isoformat()} ({settings.TIME_ZONE})")
        self.stdout.write(f"OddsPapi bookmaker: {bookmaker}")
        self.stdout.write(
            "delta conventions: raw/no-vig=left-right; raw ratio=left/right; "
            "capture seconds=right-left"
        )

        self._section("SOURCE SNAPSHOTS")
        self.stdout.write(
            f"API-Football: stored_T24={len(api_rows)} complete_books={len(api)} "
            f"unsafe_directional_books_excluded={len(api_directional_excluded)} "
            f"captured_at={','.join(sorted({_fmt_timestamp(row.captured_at) for row in api_rows})) or 'N/A'} "
            f"source_updated_at={','.join(sorted({_fmt_timestamp(row.source_updated_at) for row in api_rows})) or 'N/A'}"
        )
        self.stdout.write(
            f"OddsPapi: stored_T24={len(odd_snapshots)} complete_books={len(oddspapi)} "
            f"captured_at={','.join(sorted({_fmt_timestamp(row.captured_at) for row in odd_snapshots})) or 'N/A'} "
            f"source_updated_at={','.join(sorted({_fmt_timestamp(row.source_updated_at) for row in odd_snapshots})) or 'N/A'}"
        )
        self.stdout.write(
            f"BETON: canonical_snapshot={'yes' if beton_snapshot else 'no'} "
            f"captured_at={_fmt_timestamp(beton_snapshot.captured_at if beton_snapshot else None)} "
            f"events={beton_event_count} "
            f"safely_resolved={beton_safe_count if beton_safe_count is not None else 'NOT_AVAILABLE'} "
            f"complete_books={len(beton) if beton_safe_count is not None else 'NOT_AVAILABLE'}"
        )

        self._section("FIXTURE SIDE CONSISTENCY")
        if not api_side_consistency:
            self.stdout.write("No stored API-Football odds fixtures.")
        for match_id in sorted(api_side_consistency):
            row = api_side_consistency[match_id]
            self.stdout.write(f"match={match_id}")
            self.stdout.write(
                f"canonical={row.canonical_home_name} vs {row.canonical_away_name}"
            )
            self.stdout.write(
                "provider_raw="
                f"{row.provider_home_name or 'N/A'} vs {row.provider_away_name or 'N/A'}"
            )
            self.stdout.write(f"classification={row.classification}")
            self.stdout.write(f"direction_safe={row.is_direction_safe}")
            self.stdout.write(f"evidence_source={row.evidence_source or 'N/A'}")
            if not row.is_direction_safe:
                excluded_count = sum(
                    key[0] == match_id for key in api_directional_excluded
                )
                self.stdout.write(
                    f"API_DIRECTION_UNSAFE reason={row.reason} "
                    f"excluded_directional_books={excluded_count}"
                )

        self._section("BETON SAFE RESOLUTION PROVENANCE")
        self.stdout.write("API CONTEXT")
        if beton_snapshot is None:
            self.stdout.write("status: NOT_APPLICABLE")
            self.stdout.write("reconstruction: NOT_AVAILABLE")
        elif beton_context and beton_context.status == ApiContextStatus.AVAILABLE_VALID:
            manifest = beton_context.manifest or {}
            self.stdout.write("status: AVAILABLE_VALID")
            self.stdout.write(f"schema: {manifest['schema_version']}")
            self.stdout.write(f"manifest captured_at: {manifest['manifest_captured_at']}")
            self.stdout.write(f"BETON captured_at: {manifest['beton_snapshot_captured_at']}")
            self.stdout.write(f"capture delta seconds: {manifest['capture_delta_seconds']}")
            self.stdout.write(f"fixtures frozen: {manifest['fixture_count']}")
            self.stdout.write(f"manifest sha256: {manifest['manifest_sha256']}")
            self.stdout.write(f"BETON snapshot sha256: {manifest['beton_snapshot_sha256']}")
            self.stdout.write("reconstruction: IMMUTABLE_CAPTURE_TIME_CONTEXT")
        elif beton_context and beton_context.status == ApiContextStatus.MISSING_LEGACY:
            self.stdout.write("status: LEGACY_CONTEXT_MISSING")
            self.stdout.write("reconstruction: NOT_AVAILABLE")
        self.stdout.write(
            "canonical=shared resolve_safe_fixtures safe_resolution; "
            "baseline=BetonFixtureMatcher before deterministic safe-rule recovery"
        )
        if beton_resolution is None:
            self.stdout.write("No canonical BETON snapshot; resolution unavailable.")
        else:
            safe_ids = beton_resolution["safe_ids"]
            baseline_ids = beton_resolution["baseline_ids"]
            self.stdout.write(f"canonical safe count: {len(safe_ids)}")
            self.stdout.write(f"baseline count: {len(baseline_ids)}")
            self.stdout.write(
                f"baseline intersection: {sorted(beton_resolution['baseline_intersection'])}"
            )
            self.stdout.write(f"safe recoveries: {sorted(beton_resolution['recovered_ids'])}")
            self.stdout.write(
                f"baseline-only IDs: {sorted(beton_resolution['baseline_only_ids'])}"
            )
            self.stdout.write(
                "consumer invariant: cross-source BETON fixture IDs are the canonical "
                f"safe fixture IDs ({beton_fixture_ids == safe_ids})"
            )
            self.stdout.write(
                "configuration: same canonical snapshot, en-GB filter, local-day filter, "
                "API fixture loader, and default BetonFixtureMatcher"
            )
            self.stdout.write(
                "shared resolver runs EntityResolutionAuditor -> "
                "CompetitionResolutionAuditor -> TeamEntityResolutionAuditor and consumes "
                "mode_results[safe_resolution]"
            )
            self.stdout.write(
                "longitudinal coverage and cross-source odds both consume this shared result"
            )
            self.stdout.write(
                "aliases: safe_resolution does not consume inferred aliases; alias-assisted "
                "results exist only in safe_resolution_plus_aliases and are not used here"
            )
            for row in beton_resolution["differences"]:
                self.stdout.write("")
                self.stdout.write(
                    f"fixture={row['fixture_id']} api_fixture_id={row['api_fixture_id']}"
                )
                self.stdout.write(
                    f"  API: {row['api_home']} vs {row['api_away']}"
                )
                self.stdout.write(
                    f"  BETON: event_id={row['beton_event_id']} "
                    f"{row['beton_home']} vs {row['beton_away']}"
                )
                self.stdout.write(
                    f"  kickoff={_fmt_timestamp(row['kickoff'])} "
                    f"api_kickoff={_fmt_timestamp(row['api_kickoff'])} "
                    f"delta_seconds={row['kickoff_delta_seconds']}"
                )
                self.stdout.write(
                    f"  canonical_resolution={row['resolution_classification']} "
                    f"reason={row['resolution_reason']}"
                )
                self.stdout.write(
                    f"  safe_rule={row['safe_rule']} side_rules={row['side_rules']} "
                    f"evidence=home_structural_compatible:{row['home_structural_compatible']},"
                    f"away_structural_compatible:{row['away_structural_compatible']}"
                )
                self.stdout.write(
                    f"  complete_1x2={row['cross_source_complete_1x2']} "
                    f"longitudinal_usable_1x2={row['longitudinal_usable_1x2']}"
                )
                self.stdout.write(
                    "  baseline_rejection_recovered_by_canonical_pipeline "
                    f"classification={row['baseline_classification']} "
                    f"reason={row['baseline_reason']}"
                )

        self._section("SOURCE OVERLAP")
        overlap_labels = (
            ("API only", {SOURCE_API}),
            ("OddsPapi only", {SOURCE_ODDSPAPI}),
            ("BETON only", {SOURCE_BETON}),
            ("API+OddsPapi", {SOURCE_API, SOURCE_ODDSPAPI}),
            ("API+BETON", {SOURCE_API, SOURCE_BETON}),
            ("OddsPapi+BETON", {SOURCE_ODDSPAPI, SOURCE_BETON}),
            ("ALL THREE", set(SOURCES)),
        )
        known_match_ids = set(fixture_sources)
        # Prefer the frozen day universe whenever this is a historical BETON
        # comparison.  A legacy snapshot must not acquire an exact denominator
        # from today's mutable Match rows unless the explicit fallback is set.
        if beton_context and beton_context.status == ApiContextStatus.AVAILABLE_VALID:
            local_fixture_ids = {
                int(row["match_id"]) for row in beton_context.fixtures
                if row.get("api_day_universe") is True
            }
        elif (
            beton_context
            and beton_context.status == ApiContextStatus.MISSING_LEGACY
            and not options["allow_legacy_current_db"]
        ):
            local_fixture_ids = None
        else:
            local_fixtures = BetonAuditCommand()._load_api_fixtures(
                [], start=day_start, end=day_end,
            )
            local_fixture_ids = {fixture.match_id for fixture in local_fixtures}
        for label, source_set in overlap_labels:
            count = sum(sources == source_set for sources in fixture_sources.values())
            self.stdout.write(f"{label}: {count}")
        if local_fixture_ids is None:
            self.stdout.write("NONE: NOT_AVAILABLE (LEGACY_CONTEXT_MISSING)")
        else:
            self.stdout.write(f"NONE: {len(local_fixture_ids - known_match_ids)}")

        self._section("MARKET OVERLAP")
        for market in MARKETS:
            counts = Counter(
                "+".join(source for source in SOURCES if key in books_by_source[source]) or "NONE"
                for key in all_keys if key[1] == market
            )
            rendered = " ".join(f"{label}={counts[label]}" for label in (
                SOURCE_API, SOURCE_ODDSPAPI, SOURCE_BETON,
                f"{SOURCE_API}+{SOURCE_ODDSPAPI}", f"{SOURCE_API}+{SOURCE_BETON}",
                f"{SOURCE_ODDSPAPI}+{SOURCE_BETON}", "+".join(SOURCES),
            ))
            line = Decimal("2.5") if market == "TOTALS" else None
            self.stdout.write(f"{_market_label(market, line)}: {rendered}")

        self._section("PER-FIXTURE COMPARISON")
        displayed = 0
        for key in sorted(all_keys, key=str):
            present = [source for source in SOURCES if key in books_by_source[source]]
            if len(present) < 2 or displayed >= options["examples"]:
                continue
            match_id, market, line = key
            self.stdout.write(
                f"match={match_id} market={_market_label(market, line)} "
                f"line={line if line is not None else '-'} sources={'+'.join(present)}"
            )
            for source in present:
                book = books_by_source[source][key]
                selections = " ".join(
                    f"{side}={book.prices[side]} implied={book.implied[side]:.6f} "
                    f"no_vig={book.no_vig[side]:.6f} source_updated_at="
                    f"{_fmt_timestamp((book.source_updated_at_by_selection or {}).get(side, book.source_updated_at))}"
                    for side in EXPECTED[market]
                )
                self.stdout.write(
                    f"  {source}[{book.source_label}] captured_at={_fmt_timestamp(book.captured_at)} "
                    f"source_updated_at={_fmt_timestamp(book.source_updated_at)} overround={book.overround:.6f} {selections}"
                )
            for left_source, right_source in PAIR_ORDER:
                if left_source not in present or right_source not in present:
                    continue
                for row in compare_books(
                    books_by_source[left_source][key], books_by_source[right_source][key],
                ):
                    self.stdout.write(
                        f"  {left_source} vs {right_source} {row.selection}: "
                        f"raw_odds_delta={row.raw_odds_delta:.4f} "
                        f"raw_odds_ratio={row.raw_odds_ratio:.6f} "
                        f"no_vig_probability_delta_pp={row.no_vig_probability_delta_pp:.4f} "
                        f"capture_time_delta_seconds={row.capture_time_delta_seconds}"
                    )
            if len(present) == 3:
                self.stdout.write("  ALL THREE: complete canonical book available")
            displayed += 1
        if not displayed:
            self.stdout.write("No overlapping complete market books.")

        self._section("PAIRWISE SUMMARY")
        summaries = pairwise_summary(pair_rows)
        for left, right in PAIR_ORDER:
            for market in MARKETS:
                summary = summaries.get((left, right, market))
                if not summary:
                    line = Decimal("2.5") if market == "TOTALS" else None
                    self.stdout.write(
                        f"{left} vs {right} | {_market_label(market, line)}: "
                        "common_complete_books=0 selections_compared=0 "
                        "excluded_unsafe_directional_books="
                        f"{unsafe_pair_exclusions[(left, right, market)]}"
                    )
                    continue
                line = Decimal("2.5") if market == "TOTALS" else None
                self.stdout.write(
                    f"{left} vs {right} | {_market_label(market, line)}: "
                    f"common_complete_books={summary['common_complete_books']} "
                    f"selections_compared={summary['selections_compared']} "
                    f"mean_abs_no_vig_delta_pp={summary['mean_abs_no_vig_delta_pp']:.4f} "
                    f"median_abs_no_vig_delta_pp={summary['median_abs_no_vig_delta_pp']:.4f} "
                    f"p90_abs_no_vig_delta_pp={summary['p90_abs_no_vig_delta_pp']:.4f} "
                    f"maximum_abs_no_vig_delta_pp={summary['max_abs_no_vig_delta_pp']:.4f} "
                    f"mean_raw_odds_ratio={summary['mean_raw_odds_ratio']:.6f} "
                    "excluded_unsafe_directional_books="
                    f"{unsafe_pair_exclusions[(left, right, market)]}"
                )

        self._section("TOP DISAGREEMENTS")
        top = sorted(pair_rows, key=lambda row: (
            -abs(row.no_vig_probability_delta_pp), row.match_id, row.market_family,
            row.selection, row.left_source, row.right_source,
        ))[:options["examples"]]
        for row in top:
            self.stdout.write(
                f"match={row.match_id} market={_market_label(row.market_family, row.line)} "
                f"line={row.line if row.line is not None else '-'} "
                f"selection={row.selection} pair={row.left_source}/{row.right_source} "
                f"raw_odds_delta={row.raw_odds_delta:.4f} raw_odds_ratio={row.raw_odds_ratio:.6f} "
                f"no_vig_probability_delta_pp={row.no_vig_probability_delta_pp:.4f} "
                f"capture_time_delta_seconds={row.capture_time_delta_seconds} "
                f"captured_at={_fmt_timestamp(row.left_captured_at)}/{_fmt_timestamp(row.right_captured_at)}"
            )
        if not top:
            self.stdout.write("No pairwise complete-book comparisons.")

        self._section("SAFETY")
        self.stdout.write("mode: STRICTLY OFFLINE / READ ONLY")
        self.stdout.write("external HTTP calls: 0")
        self.stdout.write("database writes: 0")
        self.stdout.write("mapping modifications: 0")
        self.stdout.write("BETON aliases persisted: 0")
        self.stdout.write("Different capture times are reported, not interpreted as source errors.")
