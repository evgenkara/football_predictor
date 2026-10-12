"""Deterministic v1.1 coverage-gap analysis and quota-aware capture planning."""

from __future__ import annotations

import json
import os
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Iterable, Mapping, Sequence

from .context import get_odds_context
from .coverage import MODEL_ODDS_REQUIREMENTS, failure_reasons, model_ready
from .domain import CanonicalQuote, Cutoff, MarketId, ResolutionStatus
from .snapshots import CUTOFF_SECONDS, DEFAULT_CUTOFF_POLICY
from .taxonomy import CORE_3


CUTOFF_PRIORITY = {
    Cutoff.T24: 300,
    Cutoff.T6: 300,
    Cutoff.T1: 300,
    Cutoff.CLOSE: 200,
    Cutoff.T12: 100,
    Cutoff.T3: 100,
}


class GapReason(StrEnum):
    NO_PROVIDER_EVENT = "NO_PROVIDER_EVENT"
    NO_SAFE_IDENTITY = "NO_SAFE_IDENTITY"
    MISSING_MARKET = "MISSING_MARKET"
    INCOMPLETE_MARKET = "INCOMPLETE_MARKET"
    MISSING_TARGET_SNAPSHOT = "MISSING_TARGET_SNAPSHOT"
    STALE_QUOTE = "STALE_QUOTE"
    INVALID_QUOTE = "INVALID_QUOTE"
    PROVIDER_ERROR = "PROVIDER_ERROR"
    QUOTA_DEFERRED = "QUOTA_DEFERRED"
    AMBIGUOUS_FIXTURE = "AMBIGUOUS_FIXTURE"


@dataclass(frozen=True)
class TargetWindow:
    cutoff: Cutoff
    target_time: datetime
    opens_at: datetime
    closes_at: datetime


@dataclass(frozen=True)
class CaptureWork:
    fixture_id: int | str
    provider_fixture_id: str | None
    kickoff: datetime
    cutoff: Cutoff
    target_time: datetime
    opens_at: datetime
    closes_at: datetime
    status: str
    attempts: int
    last_attempt_at: datetime | None
    next_attempt_at: datetime | None
    captured_snapshot: datetime | None
    provider: str
    failure_reason: tuple[str, ...]
    missing_markets: tuple[str, ...]
    blockers: tuple[str, ...]
    expected_requests: int
    priority_score: int
    affordable: bool = False
    disposition: str = "PENDING"


def target_window(kickoff: datetime, cutoff: Cutoff | str) -> TargetWindow:
    """Return a pre-match window consistent with Foundation v1 tolerances."""
    cutoff = Cutoff(cutoff)
    if kickoff.tzinfo is None:
        raise ValueError("kickoff must be timezone-aware")
    target = kickoff - timedelta(seconds=CUTOFF_SECONDS[cutoff])
    tolerance = timedelta(seconds=DEFAULT_CUTOFF_POLICY.good_tolerance_seconds[cutoff])
    if cutoff is Cutoff.CLOSE:
        # Leave a five-minute safety margin for transport and transaction time.
        return TargetWindow(cutoff, kickoff, kickoff - tolerance, kickoff - timedelta(minutes=5))
    return TargetWindow(cutoff, target, target - tolerance, target)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _safe_quotes(quotes: Sequence[CanonicalQuote]) -> tuple[CanonicalQuote, ...]:
    return tuple(q for q in quotes if q.identity is None or q.identity.is_safe)


def cutoff_gap_rows(
    fixtures: Iterable, repository, provider_event_ids: Mapping[int, str] | None = None,
) -> list[dict]:
    """Classify every fixture/cutoff using immutable canonical evidence."""
    rows = []
    for fixture in fixtures:
        quotes = tuple(repository.quotes_for_fixture(fixture.id))
        safe = _safe_quotes(quotes)
        capture_times = sorted({quote.captured_at for quote in safe if quote.captured_at < fixture.start_timestamp})
        providers = sorted({quote.provider for quote in safe})
        for cutoff in Cutoff:
            window = target_window(fixture.start_timestamp, cutoff)
            before = [stamp for stamp in capture_times if stamp <= window.target_time]
            after = [stamp for stamp in capture_times if stamp > window.target_time]
            context = get_odds_context(
                fixture.id, cutoff=cutoff, required_markets=tuple(MarketId), repository=repository,
            )
            missing = tuple(sorted(m.value for m in context.missing_markets))
            missing_core = tuple(sorted(m.value for m in context.missing_markets if m in CORE_3))
            per_market_reasons = {
                market.value: [reason.value for reason in failure_reasons(context, market)]
                for market in MarketId
                if market in context.missing_markets
            }
            statuses = {r.resolution.status for r in context.markets.values()}
            reasons = set()
            has_provider_event = bool(provider_event_ids and fixture.id in provider_event_ids)
            if not quotes and not has_provider_event:
                reasons.add(GapReason.NO_PROVIDER_EVENT.value)
            elif quotes and not safe:
                reasons.add(GapReason.NO_SAFE_IDENTITY.value)
                reasons.add(GapReason.AMBIGUOUS_FIXTURE.value)
            if ResolutionStatus.PARTIAL in statuses:
                reasons.add(GapReason.INCOMPLETE_MARKET.value)
            if ResolutionStatus.STALE in statuses:
                reasons.add(GapReason.STALE_QUOTE.value)
            if ResolutionStatus.INVALID in statuses or any(w.startswith("INVALID_ODDS:") for w in context.warnings):
                reasons.add(GapReason.INVALID_QUOTE.value)
            if missing and (quotes or has_provider_event) and not capture_times:
                reasons.add(GapReason.MISSING_TARGET_SNAPSHOT.value)
            elif missing and not before:
                reasons.add(GapReason.MISSING_TARGET_SNAPSHOT.value)
            if any(
                "MISSING_MARKET" in market_reasons
                for market_reasons in per_market_reasons.values()
            ):
                reasons.add(GapReason.MISSING_MARKET.value)
            if not reasons and missing:
                reasons.add(GapReason.MISSING_TARGET_SNAPSHOT.value)
            nearest_before = max(before) if before else None
            nearest_after = min(after) if after else None
            nearest = nearest_before or nearest_after
            rows.append({
                "fixture_id": fixture.id,
                "kickoff": fixture.start_timestamp.isoformat(),
                "cutoff": cutoff.value,
                "target_time": window.target_time.isoformat(),
                "nearest_snapshot_before": _iso(nearest_before),
                "nearest_snapshot_after": _iso(nearest_after),
                "distance_from_target_seconds": (
                    abs((nearest - window.target_time).total_seconds()) if nearest else None
                ),
                "provider": providers,
                "provider_event_id": (
                    provider_event_ids.get(fixture.id) if provider_event_ids else None
                ),
                "missing_markets": list(missing),
                "missing_core_markets": list(missing_core),
                "market_reasons": per_market_reasons,
                "reason": sorted(reasons),
                "resolver_status": {
                    market.value: routed.resolution.status.value
                    for market, routed in context.markets.items()
                },
            })
    return rows


def quota_configuration(*, max_requests: int | None = None) -> dict:
    """Read the provider limit/ledger and expose explicit budget categories."""
    daily_limit = int(os.getenv("API_FOOTBALL_DAILY_LIMIT", "7500"))
    reserve = int(os.getenv("API_FOOTBALL_DAILY_RESERVE", "100"))
    configured = json.loads(os.getenv("API_FOOTBALL_QUOTA_BUDGETS", "{}"))
    ledger_path = os.getenv("API_FOOTBALL_QUOTA_LEDGER")
    ledger = {}
    ledger_error = None
    if ledger_path and Path(ledger_path).exists():
        try:
            ledger = json.loads(Path(ledger_path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            ledger_error = "INVALID_LEDGER"
    elif ledger_path:
        ledger_error = "MISSING_LEDGER"
    else:
        ledger_error = "LEDGER_NOT_CONFIGURED"
    if ledger_error is None:
        try:
            date.fromisoformat(ledger["day"])
            if (
                type(ledger.get("remaining")) is not int
                or not 0 <= ledger["remaining"] <= daily_limit
                or not isinstance(ledger.get("used"), dict)
                or any(type(value) is not int or value < 0 for value in ledger["used"].values())
            ):
                raise ValueError
        except (KeyError, TypeError, ValueError):
            ledger_error = "INVALID_LEDGER"
    remaining = ledger.get("remaining") if isinstance(ledger.get("remaining"), int) else daily_limit
    used = ledger.get("used") if isinstance(ledger.get("used"), dict) else {}
    consumer = os.getenv("API_FOOTBALL_QUOTA_CONSUMER")
    consumer_budget = configured.get(consumer) if consumer else None
    consumer_used = used.get(consumer) if consumer else None
    consumer_remaining = (
        max(0, consumer_budget - consumer_used)
        if isinstance(consumer_budget, int) and isinstance(consumer_used, int)
        else None
    )
    operational = max(0, remaining - reserve)
    if consumer_remaining is not None:
        operational = min(operational, consumer_remaining)
    if max_requests is not None:
        operational = min(operational, max(0, max_requests))
    return {
        "daily_limit": daily_limit,
        "quota_remaining": remaining,
        "emergency_recovery_reserve": reserve,
        "available_for_this_plan": operational,
        "configured_consumer_budgets": configured,
        "ledger_day": ledger.get("day"),
        "ledger_used": used,
        "consumer": consumer,
        "consumer_budget": consumer_budget,
        "consumer_used": consumer_used,
        "consumer_remaining": consumer_remaining,
        "categories": {
            "fixture_discovery": configured.get("recent", 0),
            "odds_baseline_capture": configured.get("odds", 0),
            "missing_market_retry": configured.get("odds_retry", 0),
            "late_snapshot_capture": configured.get("odds_m20", 0),
            "emergency_recovery_reserve": reserve,
        },
        "ledger_path": ledger_path,
        "ledger_valid": ledger_error is None,
        "ledger_error": ledger_error,
    }


def plan_capture(
    fixtures: Iterable,
    repository,
    *,
    now: datetime,
    provider_ids: Mapping[int, str],
    high_value_fixture_ids: frozenset[int] = frozenset(),
    request_cost_by_fixture: Mapping[int, int] | None = None,
    max_requests: int | None = None,
) -> dict:
    """Build a deterministic queue; one fixture/cutoff request can fill many markets."""
    work = []
    for row in cutoff_gap_rows(fixtures, repository, provider_ids):
        if not row["missing_core_markets"]:
            continue
        kickoff = datetime.fromisoformat(row["kickoff"])
        window = target_window(kickoff, row["cutoff"])
        fixture_id = int(row["fixture_id"])
        blockers = list(row["reason"])
        provider_id = provider_ids.get(fixture_id)
        if provider_id is None and GapReason.NO_PROVIDER_EVENT.value not in blockers:
            blockers.append(GapReason.NO_PROVIDER_EVENT.value)
        if now >= kickoff:
            disposition = "EXPIRED"
            status = "MISSED"
        elif now < window.opens_at:
            disposition = "SCHEDULED"
            status = "WAITING_WINDOW"
        elif now > window.closes_at:
            disposition = "MISSED_WINDOW"
            status = "LATE"
        else:
            disposition = "ACTIONABLE"
            status = "DUE"
        cheap_gain = len(row["missing_core_markets"])
        deadline_minutes = max(0, int((window.closes_at - now).total_seconds() / 60))
        score = (
            (1000 if fixture_id in high_value_fixture_ids else 0)
            + CUTOFF_PRIORITY[Cutoff(row["cutoff"])]
            + cheap_gain * 100
            + (200 if cheap_gain == 1 else 0)
            + max(0, 180 - min(180, deadline_minutes))
            + (50 if provider_id else 0)
            - (500 if GapReason.NO_SAFE_IDENTITY.value in blockers else 0)
        )
        estimated_cost = max(1, int((request_cost_by_fixture or {}).get(fixture_id, 1)))
        work.append(CaptureWork(
            fixture_id=fixture_id,
            provider_fixture_id=provider_id,
            kickoff=kickoff,
            cutoff=Cutoff(row["cutoff"]),
            target_time=window.target_time,
            opens_at=window.opens_at,
            closes_at=window.closes_at,
            status=status,
            attempts=0,
            last_attempt_at=None,
            next_attempt_at=(now if disposition == "ACTIONABLE" else window.opens_at if disposition == "SCHEDULED" else None),
            captured_snapshot=(
                datetime.fromisoformat(row["nearest_snapshot_before"])
                if row["nearest_snapshot_before"] else None
            ),
            provider="api_football",
            failure_reason=tuple(sorted(set(blockers))),
            missing_markets=tuple(row["missing_core_markets"]),
            blockers=tuple(sorted(set(blockers))),
            expected_requests=estimated_cost,
            priority_score=score,
            disposition=disposition,
        ))
    work.sort(key=lambda item: (
        item.disposition != "ACTIONABLE", -item.priority_score, item.closes_at,
        item.kickoff, item.fixture_id, item.cutoff.value,
    ))
    quota = quota_configuration(max_requests=max_requests)
    available = quota["available_for_this_plan"]
    required_requests = sum(
        item.expected_requests for item in work
        if item.disposition in {"ACTIONABLE", "SCHEDULED"}
        and item.provider_fixture_id is not None
    )
    result = []
    spent = 0
    for item in work:
        affordable = (
            item.disposition in {"ACTIONABLE", "SCHEDULED"}
            and item.provider_fixture_id is not None
            and spent + item.expected_requests <= available
        )
        disposition = item.disposition
        blockers = list(item.blockers)
        if item.disposition in {"ACTIONABLE", "SCHEDULED"} and not affordable:
            disposition = "QUOTA_DEFERRED" if item.provider_fixture_id else "NO_PROVIDER_EVENT"
            if disposition == "QUOTA_DEFERRED":
                blockers.append(GapReason.QUOTA_DEFERRED.value)
        if affordable:
            spent += item.expected_requests
        payload = asdict(item)
        for key in (
            "kickoff", "target_time", "opens_at", "closes_at", "last_attempt_at",
            "next_attempt_at", "captured_snapshot",
        ):
            payload[key] = payload[key].isoformat() if payload[key] else None
        payload["cutoff"] = item.cutoff.value
        payload["affordable"] = affordable
        payload["disposition"] = disposition
        payload["blockers"] = sorted(set(blockers))
        result.append(payload)
    counts = Counter(item["disposition"] for item in result)
    request_categories = Counter()
    for item in result:
        if not item["affordable"]:
            continue
        if item["cutoff"] == Cutoff.CLOSE.value:
            category = "late_snapshot_capture"
        elif GapReason.STALE_QUOTE.value in item["blockers"]:
            category = "missing_market_retry"
        else:
            category = "odds_baseline_capture"
        request_categories[category] += item["expected_requests"]
    request_categories["fixture_discovery"] = 0
    return {
        "schema_version": "magicscore_odds_capture_plan_v1_1",
        "generated_at": now.isoformat(),
        "required_requests_today": required_requests,
        "planned_requests": spent,
        "targets_affordable": sum(item["affordable"] for item in result),
        "targets_deferred": counts["QUOTA_DEFERRED"],
        "quota": quota,
        "priority_distribution": dict(sorted(counts.items())),
        "expected_request_cost_by_category": dict(sorted(request_categories.items())),
        "targets": result,
    }


def complementarity(fixtures: Iterable, repository) -> dict:
    source_sets = Counter({
        "api_football_only": 0,
        "oddspapi_only": 0,
        "beton_only": 0,
        "api_football+oddspapi": 0,
        "api_football+beton": 0,
        "oddspapi+beton": 0,
        "all_sources": 0,
        "no_source": 0,
    })
    marginal = defaultdict(lambda: defaultdict(Counter))
    providers = ("api_football", "oddspapi", "beton_altenar")
    fixture_list = list(fixtures)
    for fixture in fixture_list:
        quotes = _safe_quotes(tuple(repository.quotes_for_fixture(fixture.id)))
        present = frozenset(q.provider for q in quotes)
        key = {
            frozenset(): "no_source",
            frozenset(("api_football",)): "api_football_only",
            frozenset(("oddspapi",)): "oddspapi_only",
            frozenset(("beton_altenar",)): "beton_only",
            frozenset(("api_football", "oddspapi")): "api_football+oddspapi",
            frozenset(("api_football", "beton_altenar")): "api_football+beton",
            frozenset(("oddspapi", "beton_altenar")): "oddspapi+beton",
            frozenset(providers): "all_sources",
        }.get(present, "other")
        source_sets[key] += 1
        for cutoff in Cutoff:
            all_context = get_odds_context(fixture.id, cutoff, tuple(MarketId), repository=repository)
            for market, routed in all_context.markets.items():
                if routed.resolution.status is ResolutionStatus.EXACT_OR_GOOD:
                    marginal[cutoff.value][market.value][routed.resolution.provider] += 1
    total = len(fixture_list)
    return {
        "fixture_source_combinations": {
            key: {"count": value, "percentage": round(100 * value / total, 3) if total else 0.0}
            for key, value in sorted(source_sets.items())
        },
        "marginal_provider_contribution": {
            cutoff: {market: dict(sorted(counts.items())) for market, counts in sorted(markets.items())}
            for cutoff, markets in sorted(marginal.items())
        },
    }


def readiness_board(fixtures: Iterable, repository) -> dict:
    fixture_list = list(fixtures)
    counts = {cutoff.value: Counter() for cutoff in Cutoff}
    best = Counter()
    any_usable = Counter()
    preference = (Cutoff.CLOSE, Cutoff.T1, Cutoff.T3, Cutoff.T6, Cutoff.T12, Cutoff.T24)
    for fixture in fixture_list:
        ready_by_model = defaultdict(list)
        for cutoff in Cutoff:
            context = get_odds_context(fixture.id, cutoff, tuple(MarketId), repository=repository)
            available = frozenset(
                market for market, routed in context.markets.items()
                if routed.resolution.status is ResolutionStatus.EXACT_OR_GOOD
            )
            for model, requirement in MODEL_ODDS_REQUIREMENTS.items():
                if model_ready(available, requirement):
                    counts[cutoff.value][model] += 1
                    ready_by_model[model].append(cutoff)
        for model, cutoffs in ready_by_model.items():
            any_usable[model] += 1
            chosen = next(cutoff for cutoff in preference if cutoff in cutoffs)
            best[f"{model}:{chosen.value}"] += 1
    total = len(fixture_list)
    metric = lambda n: {"count": n, "percentage": round(100 * n / total, 3) if total else 0.0}
    return {
        "by_cutoff": {
            cutoff: {model: metric(rows[model]) for model in MODEL_ODDS_REQUIREMENTS}
            for cutoff, rows in counts.items()
        },
        "ANY_USABLE_CUTOFF": {model: metric(any_usable[model]) for model in MODEL_ODDS_REQUIREMENTS},
        "BEST_PREMATCH_CUTOFF_AVAILABLE": {
            model: {cutoff.value: best[f"{model}:{cutoff.value}"] for cutoff in preference}
            for model in MODEL_ODDS_REQUIREMENTS
        },
        "scientific_comparison_warning": "Cutoff-specific rows are not interchangeable; ANY/BEST are operational telemetry only.",
    }


def provider_coverage_detail(fixtures: Iterable, repository) -> dict:
    """Gross, overlap and market/cutoff gaps using each provider in isolation."""
    fixture_list = list(fixtures)
    provider_names = ("api_football", "oddspapi", "beton_altenar")
    quote_sets = {
        fixture.id: _safe_quotes(tuple(repository.quotes_for_fixture(fixture.id)))
        for fixture in fixture_list
    }
    covered = {
        provider: {
            fixture.id for fixture in fixture_list
            if any(quote.provider == provider for quote in quote_sets[fixture.id])
        }
        for provider in provider_names
    }
    detail = {}
    for provider in provider_names:
        filtered = InMemoryProviderRepository(quote_sets, provider)
        by_cutoff = {}
        for cutoff in Cutoff:
            market_good = Counter()
            core_good = 0
            for fixture in fixture_list:
                context = get_odds_context(
                    fixture.id, cutoff, tuple(MarketId), repository=filtered,
                )
                available = {
                    market for market, routed in context.markets.items()
                    if routed.resolution.status is ResolutionStatus.EXACT_OR_GOOD
                }
                for market in available:
                    market_good[market.value] += 1
                core_good += int(CORE_3.issubset(available))
            by_cutoff[cutoff.value] = {
                "core_3_good": core_good,
                "source_covered_but_core_3_missing": len(covered[provider]) - core_good,
                "markets_good": {
                    market.value: market_good[market.value] for market in MarketId
                },
                "source_covered_but_market_missing": {
                    market.value: len(covered[provider]) - market_good[market.value]
                    for market in MarketId
                },
            }
        detail[provider] = {
            "gross_source_coverage": len(covered[provider]),
            "by_cutoff": by_cutoff,
        }
    detail["overlap"] = {
        "api_football_and_oddspapi": len(covered["api_football"] & covered["oddspapi"]),
        "api_football_and_beton": len(covered["api_football"] & covered["beton_altenar"]),
        "all_sources": len(set.intersection(*(set(value) for value in covered.values()))),
    }
    detail["marginal_unique"] = {
        provider: len(ids - set().union(*(covered[other] for other in provider_names if other != provider)))
        for provider, ids in covered.items()
    }
    detail["api_football_collection_assessment"] = {
        "endpoint_scope": "fixture odds endpoint returns bookmakers and markets together",
        "pagination_policy": "all pages required before persistence; partial pages are discarded",
        "missing_market_action": "retry only the exact fixture/target; no evidence supports blind alternate-endpoint polling",
        "late_capture_action": "schedule only inside canonical target windows",
    }
    return detail


class InMemoryProviderRepository:
    def __init__(self, quote_sets, provider):
        self.quote_sets = quote_sets
        self.provider = provider

    def quotes_for_fixture(self, fixture_id):
        return tuple(
            quote for quote in self.quote_sets.get(fixture_id, ())
            if quote.provider == self.provider
        )


def market_blockers(gap_rows: Iterable[dict]) -> dict:
    counts = defaultdict(lambda: defaultdict(Counter))
    totals = defaultdict(Counter)
    for row in gap_rows:
        providers = row.get("provider") or ["none"]
        for market, reasons in (row.get("market_reasons") or {}).items():
            if "MISSING_MARKET" not in reasons:
                continue
            totals[row["cutoff"]][market] += 1
            for provider in providers:
                counts[row["cutoff"]][market][provider] += 1
    return {
        cutoff: {
            market: {
                "total": totals[cutoff][market],
                "by_provider": dict(sorted(rows.items())),
            }
            for market, rows in sorted(markets.items())
        }
        for cutoff, markets in sorted(counts.items())
    }
