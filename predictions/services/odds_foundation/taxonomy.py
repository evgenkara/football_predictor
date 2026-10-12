"""Canonical v1 market vocabulary and semantic validation."""

from __future__ import annotations

from dataclasses import dataclass

from .domain import MarketId, SelectionId


@dataclass(frozen=True)
class MarketSpec:
    market: MarketId
    selections: frozenset[SelectionId]
    fixed_line: float | None
    line_required: bool
    mutually_exclusive: bool


MARKET_SPECS = {
    MarketId.MATCH_WINNER_1X2: MarketSpec(
        MarketId.MATCH_WINNER_1X2,
        frozenset((SelectionId.HOME, SelectionId.DRAW, SelectionId.AWAY)),
        None,
        False,
        True,
    ),
    MarketId.TOTAL_GOALS_15: MarketSpec(
        MarketId.TOTAL_GOALS_15,
        frozenset((SelectionId.OVER, SelectionId.UNDER)),
        1.5,
        True,
        True,
    ),
    MarketId.TOTAL_GOALS_25: MarketSpec(
        MarketId.TOTAL_GOALS_25,
        frozenset((SelectionId.OVER, SelectionId.UNDER)),
        2.5,
        True,
        True,
    ),
    MarketId.TOTAL_GOALS_35: MarketSpec(
        MarketId.TOTAL_GOALS_35,
        frozenset((SelectionId.OVER, SelectionId.UNDER)),
        3.5,
        True,
        True,
    ),
    MarketId.BTTS: MarketSpec(
        MarketId.BTTS,
        frozenset((SelectionId.YES, SelectionId.NO)),
        None,
        False,
        True,
    ),
    MarketId.DOUBLE_CHANCE: MarketSpec(
        MarketId.DOUBLE_CHANCE,
        frozenset((SelectionId.HOME_DRAW, SelectionId.DRAW_AWAY, SelectionId.HOME_AWAY)),
        None,
        False,
        False,
    ),
    MarketId.ASIAN_HANDICAP: MarketSpec(
        MarketId.ASIAN_HANDICAP,
        frozenset((SelectionId.HOME, SelectionId.AWAY)),
        None,
        True,
        True,
    ),
}

ALL_V1_MARKETS = tuple(MarketId)
CORE_3 = frozenset((MarketId.MATCH_WINNER_1X2, MarketId.TOTAL_GOALS_25, MarketId.BTTS))
GOAL_MARKETS = frozenset((
    MarketId.TOTAL_GOALS_15,
    MarketId.TOTAL_GOALS_25,
    MarketId.TOTAL_GOALS_35,
    MarketId.BTTS,
))
FULL_V1 = frozenset(ALL_V1_MARKETS)


def spec_for(market: MarketId) -> MarketSpec:
    return MARKET_SPECS[MarketId(market)]


def canonical_total_market(line: float) -> MarketId | None:
    return {
        1.5: MarketId.TOTAL_GOALS_15,
        2.5: MarketId.TOTAL_GOALS_25,
        3.5: MarketId.TOTAL_GOALS_35,
    }.get(float(line))
