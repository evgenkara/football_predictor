"""Django boundary for v1.1 offline operational reports."""

from __future__ import annotations

from collections import Counter
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from football.models import ExternalMatchId, ExternalProvider, Match
from predictions.models import ApiFootballOddsSnapshot, MagicscorePredictionSnapshot

from .context import get_odds_context
from .coverage import coverage_report
from .domain import Cutoff, MarketId
from .expansion import (
    complementarity,
    cutoff_gap_rows,
    market_blockers,
    plan_capture,
    provider_coverage_detail,
    readiness_board,
)
from .repository import DjangoOddsRepository, InMemoryOddsRepository, load_beton_quotes_for_date


KYIV = ZoneInfo("Europe/Kyiv")


def load_universe(start_date: date, days: int, beton_history_root: str):
    start = datetime.combine(start_date, time.min, tzinfo=KYIV)
    end = start + timedelta(days=days)
    fixtures = list(
        Match.objects.filter(start_timestamp__gte=start, start_timestamp__lt=end)
        .select_related("home_team", "away_team", "tournament")
        .order_by("start_timestamp", "id")
    )
    repository = DjangoOddsRepository().preload([fixture.id for fixture in fixtures])
    beton_quotes = []
    beton_diagnostics = []
    for offset in range(days):
        day = start_date + timedelta(days=offset)
        quotes, diagnostics = load_beton_quotes_for_date(day, beton_history_root)
        beton_quotes.extend(quotes)
        beton_diagnostics.append({"date": day.isoformat(), **diagnostics})
    return (
        fixtures,
        InMemoryOddsRepository((*repository.quotes, *beton_quotes)),
        beton_diagnostics,
    )


def build_operational_report(
    *, start_date: date, days: int, now: datetime, beton_history_root: str,
    max_requests: int | None = None,
) -> dict:
    fixtures, repository, beton_diagnostics = load_universe(
        start_date, days, beton_history_root,
    )
    ids = [fixture.id for fixture in fixtures]
    provider_ids = dict(
        ExternalMatchId.objects.filter(
            provider=ExternalProvider.API_FOOTBALL, match_id__in=ids,
        ).values_list("match_id", "external_id")
    )
    high_value = frozenset(
        MagicscorePredictionSnapshot.objects.filter(
            match_id__in=ids, snapshot_label__iexact="PROSPECTIVE", high_confidence=True,
        ).values_list("match_id", flat=True)
    )
    request_costs = {}
    for fixture_id, raw_data in ApiFootballOddsSnapshot.objects.filter(
        match_id__in=ids,
    ).values_list("match_id", "raw_data"):
        pagination = raw_data.get("pagination") if isinstance(raw_data, dict) else None
        pages = pagination.get("total") if isinstance(pagination, dict) else 1
        try:
            pages = max(1, int(pages))
        except (TypeError, ValueError):
            pages = 1
        request_costs[fixture_id] = max(request_costs.get(fixture_id, 1), pages)
    gaps = cutoff_gap_rows(fixtures, repository, provider_ids)
    current = {}
    for cutoff in Cutoff:
        current[cutoff.value] = coverage_report([
            get_odds_context(
                fixture.id, cutoff, tuple(MarketId), repository=repository,
            )
            for fixture in fixtures
        ])
    plan = plan_capture(
        fixtures, repository, now=now, provider_ids=provider_ids,
        high_value_fixture_ids=high_value, request_cost_by_fixture=request_costs,
        max_requests=max_requests,
    )
    return {
        "schema_version": "magicscore_odds_coverage_expansion_v1_1",
        "generated_at": now.isoformat(),
        "date": start_date.isoformat(),
        "days": days,
        "fixture_count": len(fixtures),
        "source_diagnostics": {"beton_altenar": beton_diagnostics},
        "current_coverage": {"cutoffs": current},
        "cutoff_gap_analysis": {
            "schema_version": "magicscore_cutoff_gap_analysis_v1_1",
            "rows": gaps,
            "reason_counts": dict(sorted(
                Counter(
                    reason for row in gaps for reason in row["reason"]
                ).items()
            )),
        },
        "capture_plan": plan,
        "provider_complementarity": complementarity(fixtures, repository),
        "provider_coverage_detail": provider_coverage_detail(fixtures, repository),
        "market_blockers": market_blockers(gaps),
        "model_readiness": readiness_board(fixtures, repository),
    }


def expected_coverage_after_plan(report: dict) -> dict:
    current = report["current_coverage"]
    actionable = [
        row for row in report["capture_plan"]["targets"] if row["affordable"]
    ]
    return {
        "schema_version": "magicscore_expected_coverage_after_plan_v1_1",
        "current_achieved": current,
        "guaranteed_from_already_known_data": current,
        "conditional_on_provider_response": {
            "planned_targets": len(actionable),
            "planned_requests": sum(row["expected_requests"] for row in actionable),
            "maximum_target_opportunities": [
                {key: row[key] for key in (
                    "fixture_id", "cutoff", "missing_markets", "provider_fixture_id",
                )}
                for row in actionable
            ],
            "warning": (
                "These are opportunities, not achieved coverage. Provider availability, "
                "market completeness, pagination and identity validation remain conditions."
            ),
        },
        "requires_identity_work": sum(
            "NO_SAFE_IDENTITY" in row["blockers"]
            for row in report["capture_plan"]["targets"]
        ),
        "requires_additional_provider": sum(
            row["provider_fixture_id"] is None
            for row in report["capture_plan"]["targets"]
        ),
    }
