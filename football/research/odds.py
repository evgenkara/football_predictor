"""Strict API-Football full-match market normalization, isolated per bookmaker."""
from collections import defaultdict
from decimal import Decimal, InvalidOperation
import math

MARKETS = {
    1: ('1X2', 'Match Winner', ('Home', 'Draw', 'Away')),
    5: ('OU25', 'Goals Over/Under', ('Over 2.5', 'Under 2.5')),
    8: ('BTTS', 'Both Teams Score', ('Yes', 'No')),
}


def probabilities(odds):
    values = [float(Decimal(str(x))) for x in odds]
    if any(not math.isfinite(x) or x <= 1 for x in values):
        raise ValueError('decimal odds must be finite and greater than one')
    raw = [1 / x for x in values]
    total = sum(raw)
    return dict(raw=raw, fair=[p / total for p in raw], overround=total - 1)


def normalize_markets(raw):
    """Reject duplicate blocks/outcomes, never fill gaps from another bookmaker.

    Unknown markets are ignored, named/ID conflicts and malformed known markets
    are exported as rejects. Other total lines cannot complete the 2.5 market.
    """
    groups = defaultdict(list)
    rejected = []
    pages = raw.get('pages', [raw])
    try:
        for page in pages:
            for response in page['response']:
                for book in response['bookmakers']:
                    for bet in book['bets']:
                        if bet.get('id') in MARKETS:
                            groups[(str(book.get('id', '')), bet['id'])].append((book, bet))
    except (TypeError, KeyError, AttributeError):
        return [], [dict(reason='MALFORMED_PAYLOAD')]
    complete = []
    for (bid, market_id), blocks in sorted(groups.items()):
        market, expected_name, outcomes = MARKETS[market_id]
        book, bet = blocks[0]
        reason = None
        values = {}
        if not bid.isdigit() or int(bid) <= 0 or not book.get('name'):
            reason = 'MISSING_BOOKMAKER_IDENTITY'
        elif len(blocks) != 1:
            reason = 'DUPLICATE_MARKET'
        elif bet.get('name') != expected_name:
            reason = 'MARKET_ID_NAME_CONFLICT'
        if any(any(obj.get(k) for k in ('suspended', 'blocked')) or obj.get('active') is False for obj in (book, bet)):
            reason = reason or 'SUSPENDED'
        try:
            for item in bet['values']:
                name = item['value']
                if market == 'OU25' and name not in outcomes:
                    continue
                if name not in outcomes:
                    reason = reason or 'UNEXPECTED_OUTCOME'
                    continue
                if name in values:
                    reason = reason or 'DUPLICATE_OUTCOME'
                if any(item.get(k) for k in ('suspended', 'blocked')) or item.get('active') is False:
                    reason = reason or 'SUSPENDED'
                number = Decimal(str(item['odd']))
                if not number.is_finite() or number <= 1:
                    raise ValueError('invalid odds')
                values[name] = float(number)
            if set(values) != set(outcomes):
                reason = reason or 'INCOMPLETE_MARKET'
            if not reason:
                probs = probabilities([values[n] for n in outcomes])
                if any(x > 1000 for x in values.values()) or not 0 <= probs['overround'] <= .5:
                    reason = 'IMPLAUSIBLE_MARKET'  # Prespecified review rule; never clip.
        except (InvalidOperation, ValueError, TypeError, KeyError, AttributeError, OverflowError):
            reason = reason or 'MALFORMED_ODDS'
        base = dict(bookmaker_id=bid, bookmaker_name=book.get('name'), market=market,
                    provider_market_id=market_id, outcomes=list(outcomes), odds=values)
        if reason == 'IMPLAUSIBLE_MARKET':
            base.update(probs)
        if reason:
            rejected.append(dict(**base, reason=reason))
        else:
            complete.append(dict(**base, **probs))
    return complete, rejected
