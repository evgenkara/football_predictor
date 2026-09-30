"""Read-only API-Football fixture-side consistency checks.

Directional historical odds are safe only when their Home/Away meaning can be
joined to the canonical fixture sides.  This module deliberately reports
conflicts; it never swaps sides or mutates fixture data.
"""

from __future__ import annotations

import re
import unicodedata

from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Mapping

from football.models import ExternalProvider, ExternalTeamId


class FixtureSideClassification(StrEnum):
    CONSISTENT = "CONSISTENT"
    REVERSED = "REVERSED"
    RAW_MISSING = "RAW_MISSING"
    UNRESOLVED = "UNRESOLVED"
    CONFLICT = "CONFLICT"


@dataclass(frozen=True)
class ProviderFixtureSides:
    home_id: str | None
    home_name: str | None
    away_id: str | None
    away_name: str | None
    evidence_source: str


@dataclass(frozen=True)
class FixtureSideConsistency:
    classification: FixtureSideClassification
    canonical_home_id: int
    canonical_home_name: str
    canonical_away_id: int
    canonical_away_name: str
    canonical_home_provider_id: str | None
    canonical_away_provider_id: str | None
    provider_home_id: str | None
    provider_home_name: str | None
    provider_away_id: str | None
    provider_away_name: str | None
    evidence_source: str | None
    reason: str
    is_direction_safe: bool


SYMMETRIC_MARKETS = frozenset({
    "BTTS",
    "TOTAL",
    "TOTALS",
    "TOTAL_GOALS",
})

DIRECTIONAL_MARKETS = frozenset({
    "1X2",
    "RESULT_1X2",
    "DOUBLE_CHANCE",
    "DNB",
    "DRAW_NO_BET",
    "ASIAN_HANDICAP",
    "HANDICAP",
    "TEAM_TOTAL",
    "TEAM_TOTALS",
    "HOME_TEAM_TOTAL",
    "AWAY_TEAM_TOTAL",
})

DIRECTIONAL_SELECTIONS = frozenset({
    "HOME",
    "AWAY",
    "1X",
    "12",
    "X2",
})


def is_direction_sensitive_market(
    market_family: str,
    selections: Any = (),
) -> bool:
    """Return whether a normalized market depends on Home/Away orientation."""
    family = str(market_family or "").strip().upper()
    selection_keys = {str(value).strip().upper() for value in selections}
    if any(
        value in DIRECTIONAL_SELECTIONS
        or value.startswith("HOME_")
        or value.startswith("AWAY_")
        for value in selection_keys
    ):
        return True
    if family in SYMMETRIC_MARKETS:
        return False
    if family in DIRECTIONAL_MARKETS:
        return True
    return False


def _identifier(value: Any) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip()
    return text or None


def _name(value: Any) -> str | None:
    text = str(value or "").strip()
    return text or None


def _name_key(value: Any) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).casefold()
    text = text.replace("’", "'").replace("`", "'")
    return " ".join(re.sub(r"[^\w]+", " ", text, flags=re.UNICODE).split())


def _team_identity(row: Any) -> tuple[str | None, str | None]:
    if not isinstance(row, dict):
        return None, None
    return _identifier(row.get("id")), _name(row.get("name"))


def _sides_from_team_block(teams: Any, *, evidence_source: str) -> ProviderFixtureSides | None:
    if not isinstance(teams, dict):
        return None
    home_id, home_name = _team_identity(teams.get("home"))
    away_id, away_name = _team_identity(teams.get("away"))
    return ProviderFixtureSides(
        home_id=home_id,
        home_name=home_name,
        away_id=away_id,
        away_name=away_name,
        evidence_source=evidence_source,
    )


def provider_sides_from_match_raw(raw_data: Any) -> ProviderFixtureSides | None:
    """Extract the current API-Football sides stored on ``Match.raw_data``."""
    if not isinstance(raw_data, dict):
        return None
    provider = raw_data.get("api_football")
    if not isinstance(provider, dict):
        return None
    return _sides_from_team_block(provider.get("teams"), evidence_source="CURRENT_MATCH_RAW")


def _response_rows(raw_data: Any):
    if not isinstance(raw_data, dict):
        return
    pages = raw_data.get("pages", [raw_data])
    if not isinstance(pages, list):
        return
    for page in pages:
        if not isinstance(page, dict):
            continue
        response = page.get("response")
        if isinstance(response, list):
            yield from (row for row in response if isinstance(row, dict))


def provider_sides_from_capture(raw_data: Any) -> ProviderFixtureSides | None:
    """Extract immutable capture-time sides, only when exactly one pair exists."""
    sides = []
    for row in _response_rows(raw_data):
        value = _sides_from_team_block(row.get("teams"), evidence_source="CAPTURE_RAW")
        if value is not None:
            sides.append(value)
    distinct = {
        (row.home_id, row.home_name, row.away_id, row.away_name)
        for row in sides
    }
    return sides[0] if len(distinct) == 1 else None


def _external_team_ids(match, supplied: Mapping[int, Any] | None) -> dict[int, str]:
    team_ids = (match.home_team_id, match.away_team_id)
    if supplied is not None:
        return {
            team_id: identifier
            for team_id in team_ids
            if (identifier := _identifier(supplied.get(team_id))) is not None
        }
    return {
        team_id: str(external_id)
        for team_id, external_id in ExternalTeamId.objects.filter(
            provider=ExternalProvider.API_FOOTBALL,
            team_id__in=team_ids,
        ).values_list("team_id", "external_id")
    }


def _identity_matches(
    *,
    canonical_provider_id: str | None,
    canonical_name: str,
    provider_id: str | None,
    provider_name: str | None,
) -> bool:
    # Provider IDs are authoritative when both are available.  Exact normalized
    # names are a conservative fallback, not an alias/fuzzy resolver.
    if canonical_provider_id is not None and provider_id is not None:
        return canonical_provider_id == provider_id
    return bool(_name_key(canonical_name) and _name_key(canonical_name) == _name_key(provider_name))


def assess_fixture_side_consistency(
    match,
    *,
    external_team_ids: Mapping[int, Any] | None = None,
    capture_raw_data: Any = None,
) -> FixtureSideConsistency:
    """Classify canonical sides against immutable or current provider sides.

    Complete capture-time identities take precedence for historical odds.  If
    they are absent, current ``Match.raw_data`` is used as a safety check.  No
    inference is made from odds prices.
    """
    canonical_ids = _external_team_ids(match, external_team_ids)
    canonical_home_provider_id = canonical_ids.get(match.home_team_id)
    canonical_away_provider_id = canonical_ids.get(match.away_team_id)
    provider = (
        provider_sides_from_capture(capture_raw_data)
        or provider_sides_from_match_raw(match.raw_data)
    )

    base = {
        "canonical_home_id": match.home_team_id,
        "canonical_home_name": match.home_team.name,
        "canonical_away_id": match.away_team_id,
        "canonical_away_name": match.away_team.name,
        "canonical_home_provider_id": canonical_home_provider_id,
        "canonical_away_provider_id": canonical_away_provider_id,
    }
    if provider is None:
        return FixtureSideConsistency(
            **base,
            provider_home_id=None,
            provider_home_name=None,
            provider_away_id=None,
            provider_away_name=None,
            evidence_source=None,
            classification=FixtureSideClassification.RAW_MISSING,
            reason="PROVIDER_RAW_SIDES_MISSING",
            is_direction_safe=False,
        )

    provider_fields = {
        "provider_home_id": provider.home_id,
        "provider_home_name": provider.home_name,
        "provider_away_id": provider.away_id,
        "provider_away_name": provider.away_name,
        "evidence_source": provider.evidence_source,
    }
    if not all((
        provider.home_id or provider.home_name,
        provider.away_id or provider.away_name,
    )):
        return FixtureSideConsistency(
            **base,
            **provider_fields,
            classification=FixtureSideClassification.UNRESOLVED,
            reason="PROVIDER_SIDE_IDENTITIES_INCOMPLETE",
            is_direction_safe=False,
        )

    direct = (
        _identity_matches(
            canonical_provider_id=canonical_home_provider_id,
            canonical_name=match.home_team.name,
            provider_id=provider.home_id,
            provider_name=provider.home_name,
        )
        and _identity_matches(
            canonical_provider_id=canonical_away_provider_id,
            canonical_name=match.away_team.name,
            provider_id=provider.away_id,
            provider_name=provider.away_name,
        )
    )
    reversed_order = (
        _identity_matches(
            canonical_provider_id=canonical_home_provider_id,
            canonical_name=match.home_team.name,
            provider_id=provider.away_id,
            provider_name=provider.away_name,
        )
        and _identity_matches(
            canonical_provider_id=canonical_away_provider_id,
            canonical_name=match.away_team.name,
            provider_id=provider.home_id,
            provider_name=provider.home_name,
        )
    )
    if direct and not reversed_order:
        classification = FixtureSideClassification.CONSISTENT
        reason = "CANONICAL_PROVIDER_SIDES_CONSISTENT"
        safe = True
    elif reversed_order and not direct:
        classification = FixtureSideClassification.REVERSED
        reason = "CANONICAL_PROVIDER_SIDES_REVERSED"
        safe = False
    elif direct and reversed_order:
        classification = FixtureSideClassification.UNRESOLVED
        reason = "PROVIDER_SIDE_IDENTITIES_NOT_DISTINCT"
        safe = False
    else:
        classification = FixtureSideClassification.CONFLICT
        reason = "CANONICAL_PROVIDER_SIDES_CONFLICT"
        safe = False
    return FixtureSideConsistency(
        **base,
        **provider_fields,
        classification=classification,
        reason=reason,
        is_direction_safe=safe,
    )
