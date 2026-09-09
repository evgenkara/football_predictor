"""BV-001 research contract checks; no ORM, provider clients or betting logic.

These checks do not establish that a real provider row meets the contract.
API-Football mapping/ingestion is deliberately blocked pending source evidence.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import math


NO_VIG_METHOD = 'proportional_no_vig_v1'
START = datetime(2020, 1, 1, tzinfo=timezone.utc)
END = datetime(2025, 1, 1, tzinfo=timezone.utc)
# Existing markets.v1 namespaces, with explicit research target/selection IDs.
MARKETS = {
    '1X2': ('match_result', None, ('HOME', 'DRAW', 'AWAY')),
    'BTTS': ('both_teams_to_score', None, ('YES', 'NO')),
    'OVER_1_5': ('total_goals', '1.5', ('OVER', 'UNDER')),
    'OVER_2_5': ('total_goals', '2.5', ('OVER', 'UNDER')),
    'OVER_3_5': ('total_goals', '3.5', ('OVER', 'UNDER')),
    'HOME_OVER_1_5': ('team_totals.home', '1.5', ('OVER', 'UNDER')),
    'AWAY_OVER_1_5': ('team_totals.away', '1.5', ('OVER', 'UNDER')),
}
# Exact IDs from cache/oddspapi/markets_football.json; NOT API-Football IDs.
ODDSPAPI = {
    '101': ('1X2', {'101': 'HOME', '102': 'DRAW', '103': 'AWAY'}),
    '104': ('BTTS', {'104': 'YES', '105': 'NO'}),
    '108': ('OVER_1_5', {'108': 'OVER', '109': 'UNDER'}),
    '1010': ('OVER_2_5', {'1010': 'OVER', '1011': 'UNDER'}),
    '1012': ('OVER_3_5', {'1012': 'OVER', '1013': 'UNDER'}),
    '10226': ('HOME_OVER_1_5', {'10226': 'OVER', '10227': 'UNDER'}),
    '10242': ('AWAY_OVER_1_5', {'10242': 'OVER', '10243': 'UNDER'}),
}


def aware(value):
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError('Timezone-aware timestamp required')
    return value.astimezone(timezone.utc)


def development_kickoff(value):
    value = aware(value)
    if not START <= value < END:
        raise ValueError('Outside development interval; 2025 forbidden')
    return value


def identity(value):
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError('Exact nonempty string identity required')
    return value


def bookmaker_key(provider, bookmaker_id):
    # Names are display metadata, never alias resolution or merge keys.
    return identity(provider), identity(bookmaker_id)


def map_selection(provider, market_id, selection_id, line):
    if provider != 'oddspapi':
        raise ValueError('Provider mapping unverified')
    try:
        target, selections = ODDSPAPI[identity(market_id)]
        selection = selections[identity(selection_id)]
    except KeyError as error:
        raise ValueError('Unknown provider market/selection ID') from error
    if line != MARKETS[target][1]:
        raise ValueError('Noncanonical or mismatched line')
    return target, selection


def decimal_price(value):
    if isinstance(value, bool) or value is None:
        raise ValueError('Invalid decimal odds')
    try:
        price = Decimal(str(value))
    except (InvalidOperation, ValueError) as error:
        raise ValueError('Invalid decimal odds') from error
    if not price.is_finite() or price <= 1:
        raise ValueError('Invalid decimal odds')
    return price


def implied_probability(value):
    return Decimal(1) / decimal_price(value)


@dataclass(frozen=True)
class Quote:
    match_id: int
    kickoff: datetime
    provider: str
    provider_fixture_id: str
    bookmaker_id: str
    bookmaker_name: str
    target_id: str
    selection_id: str
    line: str | None
    fetched_at: datetime
    decimal_odds: str
    raw_ref: str
    available: bool = True

    def snapshot_key(self):
        return (self.match_id, self.kickoff, self.provider, self.provider_fixture_id,
                self.bookmaker_id, self.target_id, self.line, self.fetched_at, self.raw_ref)


def validate_quote(quote, cutoff=None):
    kickoff = development_kickoff(quote.kickoff)  # before price/selection access
    stamp = aware(quote.fetched_at)
    if stamp >= kickoff:
        raise ValueError('Post-kickoff or at-kickoff odds forbidden')
    if cutoff is not None and (aware(cutoff) >= kickoff or stamp > aware(cutoff)):
        raise ValueError('Future snapshot or invalid decision cutoff')
    if type(quote.match_id) is not int or quote.match_id <= 0:
        raise ValueError('Invalid canonical match ID')
    bookmaker_key(quote.provider, quote.bookmaker_id)
    for value in (quote.provider_fixture_id, quote.bookmaker_name, quote.raw_ref):
        identity(value)
    if quote.available is not True:
        raise ValueError('Unavailable odds')
    if quote.target_id not in MARKETS:
        raise ValueError('Unknown market')
    _, line, selections = MARKETS[quote.target_id]
    if quote.line != line or quote.selection_id not in selections:
        raise ValueError('Invalid market/selection/line')
    return decimal_price(quote.decimal_odds)


def complete_set(quotes, cutoff=None):
    quotes = tuple(quotes)
    if not quotes:
        raise ValueError('Empty outcome set')
    for quote in quotes:
        validate_quote(quote, cutoff)
    if len({quote.snapshot_key() for quote in quotes}) != 1:
        raise ValueError('Mixed timestamps or inconsistent snapshot identity')
    if len({quote.bookmaker_name for quote in quotes}) != 1:
        raise ValueError('Inconsistent bookmaker metadata')
    selections = [quote.selection_id for quote in quotes]
    if len(set(selections)) != len(selections):
        raise ValueError('Duplicate selection')
    if set(selections) != set(MARKETS[quotes[0].target_id][2]):
        raise ValueError('Complete outcome set required')
    raw = {q.selection_id: implied_probability(q.decimal_odds) for q in quotes}
    total = sum(raw.values())
    return {'method': NO_VIG_METHOD, 'raw_implied_probability': raw,
            'overround': total - 1,
            'no_vig_probability': {s: p / total for s, p in raw.items()}}


def latest_before_horizon(snapshots, kickoff, hours):
    """One match/provider/bookmaker/market series; never cross-bookmaker selection.

    Input contains all observations, including unavailable/incomplete ones.
    A latest unusable observation blocks fallback to an older quote. Equal-time
    competing snapshots fail closed; source ID order does not resolve ambiguity.
    """
    kickoff = development_kickoff(kickoff)
    if type(hours) not in (int, float) or not math.isfinite(hours) or hours <= 0:
        raise ValueError('Positive finite horizon required')
    cutoff = kickoff - timedelta(hours=hours)
    eligible, series = [], set()
    for rows in snapshots:
        rows = tuple(rows)
        if not rows:
            raise ValueError('Empty observations require an availability envelope')
        for row in rows:
            if development_kickoff(row.kickoff) != kickoff:
                raise ValueError('Mixed kickoff')
            series.add((row.match_id, row.provider, row.provider_fixture_id,
                        row.bookmaker_id, row.target_id, row.line))
        if len({aware(q.fetched_at) for q in rows}) != 1:
            raise ValueError('Mixed timestamps')
        if aware(rows[0].fetched_at) <= cutoff:
            eligible.append(rows)
    if len(series) > 1:
        raise ValueError('Mixed snapshot series')
    if not eligible:
        return None
    latest = max(rows[0].fetched_at for rows in eligible)
    chosen = [rows for rows in eligible if rows[0].fetched_at == latest]
    if len(chosen) != 1:
        raise ValueError('Ambiguous equal-time snapshots')
    complete_set(chosen[0], cutoff)
    return chosen[0]


def aligned_probability(target_id, selection_id, probabilities, kickoff):
    """Validate probability identity only, NOT temporal prediction provenance."""
    development_kickoff(kickoff)  # guard before inspecting model payload
    mapping = {'1X2': {'HOME': 'H', 'DRAW': 'D', 'AWAY': 'A'},
               'BTTS': {'YES': 'btts_yes', 'NO': 'btts_no'},
               'OVER_2_5': {'OVER': 'over_2_5', 'UNDER': 'under_2_5'}}
    if target_id not in mapping or selection_id not in mapping[target_id]:
        raise ValueError('Unverified model-selection alignment')
    expected = set(mapping[target_id].values())
    if set(probabilities) != expected:
        raise ValueError('Explicit complete labelled probabilities required')
    values = list(probabilities.values())
    if any(type(p) not in (int, float) or not math.isfinite(p) or not 0 <= p <= 1 for p in values):
        raise ValueError('Invalid model probability')
    if not math.isclose(sum(values), 1, rel_tol=0, abs_tol=1e-6):
        raise ValueError('Probabilities must sum to one')
    return probabilities[mapping[target_id][selection_id]]
