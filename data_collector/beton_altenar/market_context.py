"""Provider-independent market selection, consensus, history, and cutoffs."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from statistics import mean, median
from typing import Iterable, Mapping


PROVIDER_PRIORITY = ("BETON", "API_FOOTBALL", "ODDSPAPI")
SCIENTIFIC_CUTOFFS_HOURS = {"T24": 24, "T12": 12, "T6": 6, "T3": 3, "T1": 1}


@dataclass(frozen=True)
class ProviderQuote:
    provider: str
    fixture_id: str
    market: str
    captured_at: datetime
    kickoff: datetime
    prices: Mapping[str, float]

    @property
    def complete(self) -> bool:
        required = {
            "1X2": {"HOME", "DRAW", "AWAY"},
            "BTTS": {"YES", "NO"},
            "DOUBLE_CHANCE": {"1X", "12", "X2"},
        }.get(self.market)
        present = set(self.prices)
        return bool(self.prices) and (required is None or required <= present) and all(
            float(value) > 1.0 for value in self.prices.values()
        )

    @property
    def seconds_to_kickoff(self) -> int:
        return int((self.kickoff - self.captured_at).total_seconds())


def no_vig_probabilities(prices: Mapping[str, float]) -> dict[str, float]:
    if not prices or any(float(value) <= 1.0 for value in prices.values()):
        raise ValueError("a complete market with decimal odds > 1 is required")
    implied = {key: 1.0 / float(value) for key, value in prices.items()}
    total = sum(implied.values())
    return {key: implied[key] / total for key in sorted(implied)}


def select_primary_quote(quotes: Iterable[ProviderQuote]) -> tuple[ProviderQuote | None, tuple[ProviderQuote, ...]]:
    valid = tuple(sorted((row for row in quotes if row.complete), key=lambda row: (
        PROVIDER_PRIORITY.index(row.provider) if row.provider in PROVIDER_PRIORITY else len(PROVIDER_PRIORITY),
        -row.captured_at.timestamp(), row.provider,
    )))
    return (valid[0] if valid else None), valid


def consensus(quotes: Iterable[ProviderQuote]) -> dict:
    rows = [row for row in quotes if row.complete]
    if not rows:
        return {"source_count": 0, "selections": {}}
    selection_sets = {tuple(sorted(row.prices)) for row in rows}
    if len(selection_sets) != 1:
        raise ValueError("consensus requires identical complete selections")
    by_source = {row.provider: no_vig_probabilities(row.prices) for row in rows}
    result = {}
    for selection in selection_sets.pop():
        values = [value[selection] for value in by_source.values()]
        result[selection] = {
            "median_no_vig_probability": median(values),
            "mean_no_vig_probability": mean(values),
            "min_no_vig_probability": min(values),
            "max_no_vig_probability": max(values),
            "provider_spread": max(values) - min(values),
        }
    return {
        "source_count": len(rows),
        "no_vig_by_source": by_source,
        "selections": result,
        "max_disagreement": max(value["provider_spread"] for value in result.values()),
    }


def quote_at_cutoff(
    quotes: Iterable[ProviderQuote], *, kickoff: datetime, cutoff: str,
) -> ProviderQuote | None:
    if cutoff == "CLOSE":
        boundary = kickoff
        eligible = [row for row in quotes if row.complete and row.captured_at < boundary]
    elif cutoff in SCIENTIFIC_CUTOFFS_HOURS:
        boundary = kickoff - timedelta(hours=SCIENTIFIC_CUTOFFS_HOURS[cutoff])
    else:
        raise ValueError(f"unknown scientific cutoff: {cutoff}")
    if cutoff != "CLOSE":
        eligible = [row for row in quotes if row.complete and row.captured_at <= boundary]
    return max(eligible, key=lambda row: (row.captured_at, row.provider)) if eligible else None


def line_movement(quotes: Iterable[ProviderQuote], selection: str, *, as_of: datetime) -> dict | None:
    rows = sorted(
        (row for row in quotes if row.complete and selection in row.prices and row.captured_at <= as_of),
        key=lambda row: (row.captured_at, row.provider),
    )
    if not rows:
        return None
    first, last = rows[0], rows[-1]
    first_p = no_vig_probabilities(first.prices)[selection]
    last_p = no_vig_probabilities(last.prices)[selection]
    return {
        "earliest_captured_at": first.captured_at.isoformat(),
        "latest_captured_at": last.captured_at.isoformat(),
        "earliest_probability": first_p,
        "latest_probability": last_p,
        "signed_probability_movement": last_p - first_p,
        "absolute_probability_movement": abs(last_p - first_p),
        "elapsed_seconds": int((last.captured_at - first.captured_at).total_seconds()),
        "observation_count": len(rows),
    }
