"""Pure operational telemetry and reproducible export helpers for rollout v1.2."""

from __future__ import annotations

import hashlib
import json

from .context import get_odds_context
from .domain import Cutoff, MarketId, ResolutionStatus


METRICS = {
    "ANY_SOURCE": ("any_source",),
    "1X2": ("markets", "MATCH_WINNER_1X2"),
    "OU2.5": ("markets", "TOTAL_GOALS_25"),
    "BTTS": ("markets", "BTTS"),
    "CORE_3": ("combinations", "CORE_3"),
}


def _metric(report, path):
    value = report
    for key in path:
        value = value[key]
    return value


def same_cohort_delta(before, after):
    if before.get("date") != after.get("date") or before.get("days") != after.get("days"):
        raise ValueError("coverage reports do not describe the same date range")
    result = {}
    cohort_size = None
    for cutoff in Cutoff:
        left = before["cutoffs"][cutoff.value]
        right = after["cutoffs"][cutoff.value]
        if left["total_fixtures"] != right["total_fixtures"]:
            raise ValueError("coverage reports have fixture cohort drift")
        cohort_size = left["total_fixtures"] if cohort_size is None else cohort_size
        result[cutoff.value] = {}
        for label, path in METRICS.items():
            old = _metric(left, path)
            new = _metric(right, path)
            result[cutoff.value][label] = {
                "before": old["count"],
                "after": new["count"],
                "delta": new["count"] - old["count"],
                "before_percentage": old["percentage"],
                "after_percentage": new["percentage"],
            }
    return {
        "schema_version": "magicscore_same_cohort_delta_v1_2",
        "date": before["date"],
        "days": before["days"],
        "cohort_size": cohort_size or 0,
        "cohort_drift": 0,
        "by_cutoff": result,
    }


def classify_daily_health(*, coverage, quota, collector):
    critical_reasons = []
    degraded_reasons = []
    if collector.get("partial_pagination", 0):
        critical_reasons.append("PARTIAL_PAGINATION")
    if collector.get("provider_errors", 0) >= 5:
        critical_reasons.append("PROVIDER_ERROR_BURST")
    if quota.get("remaining", 0) <= quota.get("reserve", 0):
        critical_reasons.append("QUOTA_RESERVE_BREACH")
    if collector.get("provider_available") is False:
        critical_reasons.append("PROVIDER_UNAVAILABLE")
    targets = {"T24": 65.0, "T6": 85.0, "T1": 75.0, "CLOSE": 60.0}
    for cutoff, minimum in targets.items():
        actual = coverage.get(cutoff, 0.0)
        if actual < minimum:
            degraded_reasons.append(f"CORE_3_{cutoff}_BELOW_{minimum:g}")
    if coverage.get("ANY_PROVIDER_EVENT", 0.0) < 90.0:
        degraded_reasons.append("ANY_PROVIDER_EVENT_BELOW_90")
    if collector.get("target_success_rate", 0.0) < 0.8:
        degraded_reasons.append("TARGET_SUCCESS_BELOW_80_PERCENT")
    status = "CRITICAL" if critical_reasons else "DEGRADED" if degraded_reasons else "HEALTHY"
    return {
        "schema_version": "magicscore_daily_odds_health_v1_2",
        "status": status,
        "critical_reasons": critical_reasons,
        "degraded_reasons": degraded_reasons,
        "coverage": coverage,
        "quota": quota,
        "collector": collector,
    }


def model_dataset_rows(fixtures, repository):
    rows = []
    for fixture in sorted(fixtures, key=lambda item: item.id):
        for cutoff in Cutoff:
            context = get_odds_context(
                fixture.id, cutoff, tuple(MarketId), repository=repository,
            )
            for market in MarketId:
                resolution = context.markets[market].resolution
                normalized = resolution.market
                if resolution.status is not ResolutionStatus.EXACT_OR_GOOD or normalized is None:
                    continue
                for quote in normalized.quotes:
                    rows.append({
                        "fixture_id": fixture.id,
                        "cutoff": cutoff.value,
                        "captured_at": quote.captured_at.isoformat(),
                        "market": market.value,
                        "selection": quote.selection.value,
                        "decimal_odds": quote.decimal_odds,
                        "implied_probability": quote.implied_probability,
                        "no_vig_probability": quote.no_vig_probability,
                        "overround": normalized.overround,
                        "provider": quote.provider,
                        "source_count": context.source_count,
                        "quote_quality": resolution.status.value,
                    })
    rows.sort(key=lambda row: (
        row["fixture_id"], row["cutoff"], row["market"], row["selection"],
        row["provider"], row["captured_at"], row["decimal_odds"],
    ))
    return rows


def dataset_manifest(rows):
    encoded = "".join(
        json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n"
        for row in rows
    ).encode("utf-8")
    return {
        "schema_version": "magicscore_model_odds_dataset_readiness_v1_2",
        "row_count": len(rows),
        "sha256": hashlib.sha256(encoded).hexdigest(),
        "deterministic_sort": [
            "fixture_id", "cutoff", "market", "selection", "provider",
            "captured_at", "decimal_odds",
        ],
        "network_required": False,
        "required_fields": [
            "fixture_id", "cutoff", "captured_at", "market", "selection",
            "decimal_odds", "implied_probability", "no_vig_probability",
            "overround", "provider", "source_count", "quote_quality",
        ],
    }
