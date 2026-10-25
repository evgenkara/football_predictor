"""Read-only price-first scan across all saved full-time goal-market receipts.

Frozen Shot xG* is OPTIONAL for provisional model EV; market price
comparison must still work without it. No provider HTTP, DB writes,
manual bets, Telegram or production mutations.
"""
from __future__ import annotations

import hashlib
import json
from collections import Counter
from datetime import timedelta
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from predictions.models import CanonicalOddsQuote, ApiFootballOddsSnapshot
from predictions.services.model_arena.market_first_snapshot_quotes_v1 import snapshot_quotes
from predictions.services.model_arena.market_first_full_line_v1 import (
    QUOTE_MAX_AGE_SECONDS, SUPPORTED, UNSUPPORTED_GOALS, evaluate,
    unique_best_price_opportunities,
)

ROOT = Path("artifacts/model_arena/independent_shot_xg_forward_v1")
FREEZE = ROOT / "model_freeze.json"
LEDGER = ROOT / "prospective_predictions.jsonl"
MAX_QUOTES = 60000
MAX_FUTURE = 2000
MAX_RAW_SNAPSHOTS = 800
MAX_RAW_QUOTES = 60000


def jsonsha(obj):
    return hashlib.sha256(json.dumps(
        obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode()).hexdigest()


def load_frozen(now):
    if not FREEZE.is_file() or not LEDGER.is_file():
        return [], "NO_PROSPECTIVE_MODEL_OR_LEDGER"
    freeze = json.loads(FREEZE.read_text(encoding="utf-8"))
    digest = freeze.get("model_sha256")
    if not digest or jsonsha({k: v for k, v in freeze.items() if k != "model_sha256"}) != digest:
        raise CommandError("Invalid frozen research model sha256")
    if (freeze.get("promotion_allowed") is not False or
            freeze.get("betting_allowed") is not False or
            freeze.get("mode") != "prospective_only"):
        raise CommandError("Model not pinned research-only")
    forecasts = []
    seen = set()
    with LEDGER.open(encoding="utf-8") as stream:
        for line in stream:
            if not line.strip():
                continue
            row = json.loads(line)
            mid = int(row["match_id"])
            if mid in seen or row.get("model_sha256") != digest:
                raise CommandError("Duplicate or model-drift in prospective ledger")
            seen.add(mid)
            # All old records are retained immutable in the ledger but
            # only future fixtures are offered to the scanner.
            from predictions.services.model_arena.market_first_full_line_v1 import aware
            kickoff = aware(row.get("kickoff"))
            decision = aware(row.get("decision_asof"))
            if (kickoff is not None and now < kickoff and
                    decision is not None and decision <= now):
                forecasts.append(row)
    return forecasts, "PROSPECTIVE_MODEL_PINNED"


class Command(BaseCommand):
    help = "Research-only market-first all-goal-markets odds scanner with full 1X2"

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, default=3, help="future 1..7 days")
        parser.add_argument("--max-display", type=int, default=20, help="top 0..100")

    def handle(self, *args, **options):
        days, display = options["days"], options["max_display"]
        if not 1 <= days <= 7 or not 0 <= display <= 100:
            raise CommandError("--days must be 1..7 and --max-display 0..100")
        now = timezone.now()
        canonical_ids = set(CanonicalOddsQuote.objects.filter(
            match__start_timestamp__gt=now,
            match__start_timestamp__lte=now+timedelta(days=days),
            period="FULL_TIME",
            captured_at__lte=now,
            captured_at__gte=now-timedelta(seconds=QUOTE_MAX_AGE_SECONDS),
        ).values_list("match_id", flat=True).distinct()[:MAX_FUTURE])
        raw_only_ids = set(ApiFootballOddsSnapshot.objects.filter(
            match__start_timestamp__gt=now,
            match__start_timestamp__lte=now+timedelta(days=days),
            available=True, captured_at__lte=now,
            captured_at__gte=now-timedelta(seconds=QUOTE_MAX_AGE_SECONDS),
        ).values_list("match_id", flat=True).distinct()[:MAX_FUTURE])
        futures = sorted(canonical_ids | raw_only_ids)[:MAX_FUTURE]
        canonical = list(CanonicalOddsQuote.objects.filter(
            match_id__in=futures,
            period="FULL_TIME", captured_at__lte=now,
            captured_at__gte=now-timedelta(seconds=QUOTE_MAX_AGE_SECONDS)
        ).values("match_id", "market_family", "selection", "line", "team_scope",
                 "bookmaker", "provider", "decimal_odds", "captured_at",
                 "source_updated_at", "source_snapshot_key", "source_provenance",
                 "match__start_timestamp").order_by("-captured_at", "id")[:MAX_QUOTES])
        quotes = [{**q, "kickoff_at": q["match__start_timestamp"]} for q in canonical]
        # Canonical materialization deliberately excludes DC, AH, team totals,
        # and all goal totals except O/U2.5. Read the *existing* RAW archive;
        # never fetch or spend quota, and never mutate the canonical ledger.
        raw_count = Counter()
        raw_rows = []
        if futures:
            raw = ApiFootballOddsSnapshot.objects.filter(
                match_id__in=futures, available=True,
                captured_at__lte=now,
                captured_at__gte=now-timedelta(seconds=QUOTE_MAX_AGE_SECONDS)
            ).select_related("match").order_by("-captured_at", "pk")[:MAX_RAW_SNAPSHOTS]
            for snap in raw.iterator(chunk_size=50):
                if (snap.kickoff != snap.match.start_timestamp
                        or snap.captured_at >= snap.kickoff):
                    raw_count["mismatched_snapshot_kickoff"] += 1
                    continue
                rows, issues = snapshot_quotes({
                    "id": snap.pk,
                    "match_id": snap.match_id,
                    "kickoff": snap.kickoff,
                    "captured_at": snap.captured_at,
                    "source_updated_at": snap.source_updated_at,
                    "available": snap.available,
                    "raw_data": snap.raw_data,
                })
                raw_count.update(issues)
                if len(raw_rows)+len(rows) > MAX_RAW_QUOTES:
                    raw_count["raw_capacity_reached"] += 1
                    break
                raw_rows.extend(rows)
        quotes.extend(raw_rows)
        families = Counter(row["market_family"] for row in quotes)
        providers = Counter(row["provider"] for row in quotes)
        forecasts, status = load_frozen(now)
        results, rejected = evaluate(quotes, forecasts, now=now)
        discovered = [r for r in results if r["price_candidate"]]
        priced_ge2 = [r for r in discovered if r["odds_ge_2"]]
        unique = unique_best_price_opportunities(results)
        unique_ge2 = [r for r in unique if r["odds_ge_2"]]
        model_supported = [r for r in discovered if r["model_available"]]
        model_positive = [r for r in discovered if r["research_candidate"]]
        market_positive = [r for r in unique if r.get("market_value_candidate")]
        refs = Counter(r.get("reference_status") for r in unique)
        self.stdout.write("MAGICSCORE MARKET-FIRST — ALL FULL-TIME GOALS LINE")
        self.stdout.write(f"SOURCE={status} HTTP=0 DB_WRITE=0 WOM=OFF PRODUCTION=UNTOUCHED")
        self.stdout.write(f"QUOTED_FIXTURES={len(futures)} CANONICAL_QUOTES={len(canonical)} "
                          f"RAW_QUOTES={len(raw_rows)} QUOTES={len(quotes)} "
                          f"PREMATCH_FROZEN_FORECASTS={len(forecasts)}")
        self.stdout.write(f"RAW_PARSE_DETAILS={dict(sorted(raw_count.items()))}")
        self.stdout.write(f"MARKET_COVERAGE={dict(sorted(families.items()))}")
        self.stdout.write(f"PROVIDER_COVERAGE={dict(sorted(providers.items()))}")
        self.stdout.write(f"SUPPORTED={sorted(SUPPORTED)} "
                          f"UNSCORED_WITHOUT_SPECIALIST_MODEL={sorted(UNSUPPORTED_GOALS)}")
        self.stdout.write(f"COMPARABLE_OFFERS={len(results)} "
                          f"PRICE_DISCREPANCIES={len(discovered)} "
                          f"OF_THEM_ODDS_GE_2={len(priced_ge2)} "
                          f"WITH_FROZEN_MODEL={len(model_supported)} "
                          f"PRICE_PLUS_MODEL_RESEARCH_CANDIDATES={len(model_positive)} "
                          f"REASONS={rejected}")
        per_market = Counter(row["market"] for row in discovered)
        self.stdout.write(f"PRICE_DISCREPANCIES_BY_MARKET={dict(sorted(per_market.items()))}")
        unique_by_market = Counter(row["market"] for row in unique)
        unique_matches = len({row["match_id"] for row in unique})
        self.stdout.write(
            f"UNIQUE_BEST_PRICE_OPPORTUNITIES={len(unique)} "
            f"UNIQUE_WITH_ODDS_GE_2={len(unique_ge2)} "
            f"DISTINCT_FIXTURES_WITH_OPPORTUNITIES={unique_matches} "
            f"DUPLICATE_QUALIFYING_OFFERS={len(discovered)-len(unique)}")
        self.stdout.write(
            f"UNIQUE_BY_MARKET={dict(sorted(unique_by_market.items()))}")
        self.stdout.write(
            f"MARKET_FAIR_REFERENCE={dict(sorted(refs.items()))} "
            f"MARKET_ONLY_EV_RESEARCH={len(market_positive)}")
        self.stdout.write(
            "Market reference uses >=3 other independent complete-book markets, "
            "de-vigged per bookmaker. No bookmaker model calibration; "
            "exchange commissions and execution not verified.")
        ranked_unique = sorted(unique, key=lambda r: (
            not r.get("market_value_candidate", False),
            -(r.get("market_reference_min_ev") if r.get("market_reference_min_ev") is not None else -999),
            -r["price_premium"], -r["odds"]))
        for r in ranked_unique[:display]:
            ev_label = (f"{r['model_ev']:+.2%}" if r["model_ev"] is not None
                        else "N/A")
            market_ev = r.get("market_reference_ev")
            market_floor = r.get("market_reference_min_ev")
            market_ev_label = f"{market_ev:+.2%}" if market_ev is not None else "N/A"
            market_floor_label = (f"{market_floor:+.2%}"
                                  if market_floor is not None else "N/A")
            self.stdout.write(
                f"MATCH={r['match_id']} {r['market']}/{r['selection']} "
                f"SCOPE={r['team_scope']} LINE={r['line']} "
                f"ODDS={r['odds']:.3f} OTHER_BOOK_MEDIAN={r['market_reference_odds']:.3f} "
                f"PRICE_PREMIUM={r['price_premium']:+.2%} "
                f"UNVERIFIED_MODEL_EV={ev_label} "
                f"OTHER_BOOK_NOVIG_EV={market_ev_label} "
                f"CONSERVATIVE_OTHER_BOOK_EV={market_floor_label} "
                f"OTHER_COMPLETE_BOOKS={r.get('reference_books', 0)} "
                f"REFERENCE_STATUS={r.get('reference_status', 'N/A')} "
                f"MARKET_SCREEN={int(r.get('market_value_candidate', False))} "
                f"FRESHNESS={r['source_freshness']} "
                f"QUALIFYING_BOOKS={r['qualifying_bookmaker_offers']} "
                f"BOOK={r['bookmaker']} @ {r['quote_captured_at']}")
        self.stdout.write("NOTE: unique means distinct quoted outcome/line, not independent bets. "
                          "Multiple outcomes in one fixture are correlated. "
                          "Price discrepancy IS NOT positive EV. "
                          "Model not prospectively calibrated or approved; "
                          "no betting, no parlay, no publication.")
