"""BV-002A: pure, outcome-blind prospective odds research audit (no persistence).

Candidate pre-match IDs require exact ID/name/value agreement in observed data.
This module is deliberately separate from production normalization and BV-001.
"""
from collections import Counter, defaultdict
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
import math
import re

from predictions.services.bookmaker_value_readiness import MARKETS, NO_VIG_METHOD, aware

START = datetime(2026, 9, 1, tzinfo=timezone.utc)
TARGETS = ('1X2', 'BTTS', 'OVER_2_5')
MAPPING_VERSION = 'api_football_prematch_candidate_v1'
MAPPING = {
    '1': ('Match Winner', '1X2', {'Home': 'HOME', 'Draw': 'DRAW', 'Away': 'AWAY'}),
    '8': ('Both Teams Score', 'BTTS', {'Yes': 'YES', 'No': 'NO'}),
    '5': ('Goals Over/Under', 'OVER_2_5', {'Over 2.5': 'OVER', 'Under 2.5': 'UNDER'}),
}
PRICE = re.compile(r'-?[0-9]+(?:\.[0-9]+)?\Z')
TOTAL = re.compile(r'(Over|Under) (0|[1-9][0-9]*)(?:\.[0-9]+)?\Z')


def identifier(value):
    if type(value) is int and value > 0:
        return str(value)
    if isinstance(value, str) and re.fullmatch(r'[1-9][0-9]*', value):
        return value
    raise ValueError('invalid_provider_id')


def timestamp(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace('Z', '+00:00'))
    return aware(value)


def price(value):
    if value is None:
        raise ValueError('null_price')
    if isinstance(value, bool) or not isinstance(value, (str, int, float, Decimal)):
        raise ValueError('malformed_price')
    try:
        result = Decimal(str(value))
    except InvalidOperation:
        raise ValueError('malformed_price') from None
    if not result.is_finite():
        raise ValueError('nonfinite_price')
    if not PRICE.fullmatch(str(value)):
        raise ValueError('malformed_price')
    if result <= 1:
        raise ValueError('price_le_one')
    # Bound representability for compact JSON descriptive statistics.
    if not math.isfinite(float(result)) or float(1 / result) == 0:
        raise ValueError('unrepresentable_price')
    return result


def map_selection(bet_id, name, value, line=None):
    spec = MAPPING.get(identifier(bet_id))
    if spec is None:
        raise ValueError('unknown_market')
    expected_name, target, selections = spec
    if name != expected_name:
        raise ValueError('market_name_mismatch')
    expected_line = MARKETS[target][1]
    if line is not None and (type(line) is bool or str(line) != expected_line):
        raise ValueError('unexpected_line')
    if not isinstance(value, str) or value not in selections:
        raise ValueError('unknown_selection')
    return target, selections[value], expected_line


def point_in_time(row):
    kickoff = timestamp(row['kickoff'])
    if kickoff < START:
        raise ValueError('outside_scope_2025_untouched')
    seconds = (kickoff - timestamp(row['captured_at'])).total_seconds()
    if seconds <= 0:
        raise ValueError('not_pre_kickoff')
    try:
        stored = float(row['hours_to_kickoff'])
        consistent = math.isfinite(stored) and abs(stored * 3600 - seconds) <= 1.0
    except (TypeError, ValueError, OverflowError):
        consistent = False
    return seconds, consistent


def observation_key(row):
    return (identifier(row['match_id']), identifier(row['raw_snapshot_id']),
            timestamp(row['captured_at']).isoformat(), row['provider'],
            identifier(row['fixture_id']), identifier(row['bookmaker_id']),
            row['market_id'], row['market_version'], row['line'], row['selection_id'])


def complete_set(records):
    """Return new research records only; reject cross-snapshot/bookmaker sets."""
    if not records:
        raise ValueError('missing_selection')
    keys = [observation_key(r) for r in records]
    if len({k[:-1] for k in keys}) != 1 or len({(r['kickoff'], r['bookmaker_name']) for r in records}) != 1:
        raise ValueError('mixed_observations')
    first = records[0]
    target = next((t for t in TARGETS if MARKETS[t][:2] == (first['market_id'], first['line'])), None)
    if target is None or first['market_version'] != 'markets.v1' or first['provider'] != 'api_football':
        raise ValueError('unknown_market')
    for row in records:
        if timestamp(row['kickoff']) < START or timestamp(row['captured_at']) >= timestamp(row['kickoff']):
            raise ValueError('not_pre_kickoff')
    source_updates = set()
    for row in records:
        update = row.get('provenance', {}).get('response_source_updated_at')
        if update is not None:
            try:
                update = timestamp(update).isoformat()
            except (ValueError, TypeError):
                raise ValueError('malformed_source_update') from None
        source_updates.add(update)
    if len(source_updates) > 1:
        raise ValueError('mixed_source_updates')
    selections = [r['selection_id'] for r in records]
    if len(set(selections)) != len(selections):
        raise ValueError('duplicate_selection')
    if set(selections) - set(MARKETS[target][2]):
        raise ValueError('unknown_selection')
    if set(selections) != set(MARKETS[target][2]):
        raise ValueError('missing_selection')
    q = [Decimal(1) / price(r['decimal_odds']) for r in records]
    total = sum(q)
    normalized = []
    for row, key, implied in zip(records, keys, q):
        normalized.append(dict(row, raw_implied_probability=float(implied),
            no_vig_probability=float(implied / total), no_vig_method=NO_VIG_METHOD,
            observation_id=hashlib.sha256(json.dumps(key, separators=(',', ':')).encode()).hexdigest()))
    return normalized, float(total - 1)


def response_rows(raw):
    """Read only allowlisted structure; never traverse outcomes or arbitrary keys."""
    if not isinstance(raw, dict):
        raise ValueError('malformed_payload')
    wrapped = 'pages' in raw
    pages = raw.get('pages') if wrapped else [raw]
    if not isinstance(pages, list) or not pages:
        raise ValueError('malformed_payload')
    if wrapped and 'response' in raw:
        raise ValueError('ambiguous_pagination')
    result = []
    for index, page in enumerate(pages):
        if not isinstance(page, dict) or not isinstance(page.get('response'), list):
            raise ValueError('malformed_payload')
        paging = page.get('paging')
        if paging is not None:
            if (not isinstance(paging, dict) or type(paging.get('current')) is not int
                    or type(paging.get('total')) is not int
                    or paging['current'] != index + 1 or paging['total'] != len(pages)):
                raise ValueError('incomplete_pagination')
        elif wrapped:
            raise ValueError('incomplete_pagination')
        if page.get('errors'):
            raise ValueError('provider_error_metadata')
        for i, item in enumerate(page['response']):
            if not isinstance(item, dict):
                raise ValueError('malformed_payload')
            path = f'$.pages[{index}].response[{i}]' if wrapped else f'$.response[{i}]'
            result.append((path, item))
    if wrapped:
        meta = raw.get('pagination')
        if not isinstance(meta, dict) or any(meta.get(k) != len(pages) for k in ('current', 'total', 'pages_captured')):
            raise ValueError('incomplete_pagination')
    return result, 'pages' if wrapped else 'single_response'


def quantiles(values):
    values = sorted(values)
    def at(p):
        pos = (len(values) - 1) * p
        lo, hi = math.floor(pos), math.ceil(pos)
        return values[lo] + (values[hi] - values[lo]) * (pos - lo)
    return {key: at(p) if values else None for key, p in [('p10', .1), ('median', .5), ('p90', .9)]}


def membership():
    return {'snapshots': set(), 'matches': set(), 'bookmakers': set()}


def counts(value):
    return {k + '_count': len(v) for k, v in value.items()}


def audit(rows):
    inventory, availability, failures, buckets, structures = (Counter() for _ in range(5))
    all_matches, available_matches, snapshot_ids = set(), set(), set()
    books, markets = {}, {}
    coverage = {t: {'bookmaker': membership(), 'market': membership(), 'complete': membership()} for t in TARGETS}
    per_book = defaultdict(lambda: {t: {'market': membership(), 'complete': membership()} for t in TARGETS})
    sets = {t: Counter() for t in TARGETS}
    overrounds = {t: [] for t in TARGETS}
    hours, captures, labels, structure_paths = [], [], Counter(), Counter()
    availability_by_flag = {'true': Counter(), 'false': Counter()}

    def add(container, sid, mid, bid):
        container['snapshots'].add(sid)
        container['matches'].add(mid)
        container['bookmakers'].add(bid)

    for row in rows:
        # Guard before raw_data or any other payload access, including for offline callers.
        if timestamp(row['kickoff']) < START:
            raise ValueError('outside_scope_2025_untouched')
        sid, mid = identifier(row['id']), identifier(row['match_id'])
        if sid in snapshot_ids:
            raise ValueError('duplicate_snapshot_row')
        snapshot_ids.add(sid)
        all_matches.add(mid)
        inventory['snapshots'] += 1
        available = row['available'] is True
        availability['available_true' if available else 'available_false'] += 1
        if available:
            available_matches.add(mid)
        labels[str(row['snapshot_label'])] += 1
        good_time = True
        seconds = None
        try:
            captured = timestamp(row['captured_at'])
            captures.append(captured.isoformat())
            seconds = (timestamp(row['kickoff']) - captured).total_seconds()
            h = seconds / 3600
            hours.append(h)
            buckets[next((f'{a}–{b}h' for a, b in [(6, 12), (12, 18), (18, 24), (24, 30)] if a <= h < b), 'other')] += 1
            try:
                stored = float(row['hours_to_kickoff'])
                consistent = math.isfinite(stored) and abs(stored * 3600 - seconds) <= 1
            except (ValueError, TypeError, OverflowError):
                consistent = False
            if not consistent:
                failures['hours_to_kickoff_mismatch'] += 1
            if seconds <= 0:
                raise ValueError('not_pre_kickoff')
        except (ValueError, TypeError, KeyError):
            failures['invalid_point_in_time'] += 1
            good_time = False
            if seconds is None:
                buckets['other'] += 1
        try:
            payload, shape = response_rows(row['raw_data'])
            structures[shape] += 1
        except ValueError as exc:
            failures[str(exc)] += 1
            availability['malformed_payload'] += 1
            availability_by_flag[str(available).lower()]['malformed_payload'] += 1
            continue
        has_books, has_bets, malformed = False, False, False
        groups = defaultdict(list)
        group_errors = defaultdict(Counter)
        identity_valid = True
        for path, item in payload:
            generic = '$.pages[].response[]' if shape == 'pages' else '$.response[]'
            for key in ('fixture', 'league', 'update', 'bookmakers'):
                if key in item:
                    structure_paths[generic + '.' + key] += 1
            fixture = item.get('fixture')
            try:
                if not isinstance(fixture, dict) or identifier(fixture.get('id')) != identifier(row['fixture_id']):
                    raise ValueError('fixture_identity_mismatch')
            except ValueError:
                failures['fixture_identity_mismatch_or_missing'] += 1
                identity_valid = False
            for obj_key, fields in (('fixture', ('id', 'date', 'timestamp')), ('league', ('id', 'name', 'country', 'season'))):
                obj = item.get(obj_key)
                if isinstance(obj, dict):
                    for field in fields:
                        if field in obj:
                            structure_paths[generic + '.' + obj_key + '.' + field] += 1
            if item.get('update') is not None:
                try:
                    updated = timestamp(item['update'])
                    failures['source_update_after_capture'] += int(updated > timestamp(row['captured_at']))
                except (ValueError, TypeError):
                    failures['malformed_source_update'] += 1
            bookmakers = item.get('bookmakers', [])
            if not isinstance(bookmakers, list):
                malformed = True
                continue
            has_books |= bool(bookmakers)
            for bi, book in enumerate(bookmakers):
                if not isinstance(book, dict) or not isinstance(book.get('name'), str):
                    malformed = True
                    continue
                try:
                    bid = identifier(book.get('id'))
                except ValueError:
                    failures['missing_bookmaker_id'] += 1
                    continue
                for field in ('id', 'name', 'bets'):
                    structure_paths[generic + '.bookmakers[].' + field] += int(field in book)
                name = book['name']
                bets = book.get('bets', [])
                if isinstance(bets, list):
                    has_bets |= bool(bets)
                else:
                    malformed = True
                if not available:
                    continue
                info = books.setdefault(bid, {'names': set(), **membership()})
                info['names'].add(name)
                add({k: info[k] for k in ('snapshots', 'matches', 'bookmakers')}, sid, mid, bid)
                for target in TARGETS:
                    add(coverage[target]['bookmaker'], sid, mid, bid)
                bets = book.get('bets', [])
                if not isinstance(bets, list):
                    malformed = True
                    continue
                has_bets |= bool(bets)
                for bj, bet in enumerate(bets):
                    if not isinstance(bet, dict) or not isinstance(bet.get('name'), str):
                        malformed = True
                        continue
                    try:
                        bet_id = identifier(bet.get('id'))
                    except ValueError:
                        failures['missing_market_id'] += 1
                        continue
                    for field in ('id', 'name', 'values'):
                        structure_paths[generic + '.bookmakers[].bets[].' + field] += int(field in bet)
                    market = markets.setdefault((bet_id, bet['name']), membership())
                    add(market, sid, mid, bid)
                    spec = MAPPING.get(bet_id)
                    values = bet.get('values')
                    if not isinstance(values, list):
                        malformed = True
                        values = []
                    target = spec[1] if spec else None
                    key = (bid, target)
                    if target and target != 'OVER_2_5':
                        groups[key]  # Count empty target blocks as incomplete.
                    if target == 'OVER_2_5' and not values:
                        groups[key]
                    if not spec:
                        failures['unknown_market_blocks'] += 1
                    elif bet['name'] != spec[0]:
                        groups[key]
                        group_errors[key]['market_name_mismatch'] += 1
                    for vi, value in enumerate(values):
                        if not isinstance(value, dict):
                            malformed = True
                            if target:
                                groups[key]
                                group_errors[key]['malformed_selection'] += 1
                            continue
                        structure_paths[generic + '.bookmakers[].bets[].values[].value'] += int('value' in value)
                        structure_paths[generic + '.bookmakers[].bets[].values[].odd'] += int('odd' in value)
                        structure_paths[generic + '.bookmakers[].bets[].values[].line'] += int('line' in value)
                        invalid = None
                        try:
                            price(value.get('odd'))
                        except ValueError as exc:
                            invalid = str(exc)
                            failures[invalid] += 1
                        if not target:
                            continue
                        val = value.get('value')
                        # Explicitly recognized non-target totals are inventoried, never pooled with 2.5.
                        if target == 'OVER_2_5' and isinstance(val, str) and TOTAL.fullmatch(val) and Decimal(val.split(' ')[1]) != Decimal('2.5'):
                            if value.get('line') is not None and str(value['line']) != val.split(' ')[1]:
                                groups[key]
                                group_errors[key]['unexpected_line'] += 1
                            failures['non_target_total_selections'] += 1
                            continue
                        groups[key]
                        if invalid:
                            group_errors[key][invalid] += 1
                        try:
                            _, selection, line = map_selection(bet_id, bet['name'], val, value.get('line'))
                        except ValueError as exc:
                            group_errors[key][str(exc)] += 1
                            continue
                        groups[key].append(dict(match_id=mid, fixture_id=str(row['fixture_id']),
                            kickoff=timestamp(row['kickoff']).isoformat(), captured_at=str(row['captured_at']),
                            seconds_to_kickoff=seconds, provider='api_football', bookmaker_id=bid, bookmaker_name=name,
                            market_id=MARKETS[target][0], market_version='markets.v1', selection_id=selection, line=line,
                            decimal_odds=value.get('odd'), source_updated_at=row.get('source_updated_at'),
                            raw_snapshot_id=sid, provenance=dict(mapping_version=MAPPING_VERSION,
                                raw_path=f'{path}.bookmakers[{bi}].bets[{bj}].values[{vi}]',
                                response_source_updated_at=item.get('update'))))
        reason = ('empty_response' if not payload else 'malformed_payload' if malformed else
                  'no_bookmakers' if not has_books else 'no_bets' if not has_bets else 'other')
        availability[reason] += 1
        availability_by_flag[str(available).lower()][reason] += 1
        if available != bool(payload):
            failures['availability_response_mismatch'] += 1
        for (bid, target), records in groups.items():
            add(coverage[target]['market'], sid, mid, bid)
            add(per_book[bid][target]['market'], sid, mid, bid)
            errors = group_errors[(bid, target)]
            selections = [r['selection_id'] for r in records]
            if len(selections) != len(set(selections)):
                errors['duplicate_selection'] += 1
            if set(selections) != set(MARKETS[target][2]):
                errors['missing_selection'] += 1
            if not good_time or not identity_valid or malformed:
                errors['unsafe_snapshot'] += 1
            if not errors:
                try:
                    _, overround = complete_set(records)
                except ValueError as exc:
                    errors[str(exc)] += 1
            if errors:
                sets[target]['incomplete_sets'] += 1
                sets[target].update(errors)
                invalid_prices = sum(v for k, v in errors.items() if k in ('null_price', 'nonfinite_price', 'malformed_price', 'price_le_one', 'unrepresentable_price'))
                sets[target]['invalid_prices'] += invalid_prices
                sets[target]['invalid_price_sets'] += int(invalid_prices > 0)
            else:
                sets[target]['complete_sets'] += 1
                overrounds[target].append(overround)
                if overround <= 0:
                    sets[target]['nonpositive_overround_sets'] += 1
                add(coverage[target]['complete'], sid, mid, bid)
                add(per_book[bid][target]['complete'], sid, mid, bid)

    n, a = inventory['snapshots'], availability['available_true']
    def coverage_report(c):
        complete = c['complete']
        return {**{k: counts(v) for k, v in c.items()},
                'coverage_over_all_snapshots': len(complete['snapshots']) / n if n else None,
                'coverage_over_available_snapshots': len(complete['snapshots']) / a if a else None}
    bookmaker_report = [dict(bookmaker_id=bid, names=sorted(info['names']),
        snapshots_count=len(info['snapshots']), matches_count=len(info['matches']),
        coverage_over_available_snapshots=len(info['snapshots']) / a if a else None,
        targets={t: coverage_report(per_book[bid][t]) for t in TARGETS}) for bid, info in books.items()]
    names = defaultdict(set)
    for bid, info in books.items():
        for name in info['names']:
            names[name].add(bid)
    return dict(audit_id='BV-002A', status='OPERATOR_LIVE_AUDIT_COMPLETE', scope_start=START.isoformat(),
        mapping_status='CANDIDATE_EXACT_PAIRS_REQUIRE_OPERATOR_REVIEW', mapping_version=MAPPING_VERSION,
        inventory=dict(snapshots=n, unique_matches=len(all_matches), available_matches=len(available_matches),
                       first_capture=min(captures) if captures else None, last_capture=max(captures) if captures else None,
                       snapshot_labels=dict(labels)),
        availability={k: availability[k] for k in ('available_true', 'available_false', 'empty_response',
            'no_bookmakers', 'no_bets', 'malformed_payload', 'other')},
        availability_by_flag={k: dict(v) for k, v in availability_by_flag.items()},
        availability_note='Structural evidence only; categories exclusive; other includes ordinary nonempty payloads. No upstream cause inferred.',
        point_in_time=dict(hard_rule='captured_at < kickoff', hours_quantiles=quantiles(hours),
            buckets={k: buckets[k] for k in ('6–12h', '12–18h', '18–24h', '24–30h', 'other')},
            bucket_policy='[lower, upper); exactly 30h belongs to other', label_is_exact_horizon=False,
            consistency_tolerance_seconds=1),
        structure=dict(envelopes=dict(structures), observed_paths=dict(sorted(structure_paths.items()))),
        bookmakers=dict(unique_ids=len(books), unique_names=len(names),
            aliases=[dict(bookmaker_id=bid, names=sorted(i['names'])) for bid, i in sorted(books.items()) if len(i['names']) > 1],
            shared_names=[dict(name=name, bookmaker_ids=sorted(ids)) for name, ids in sorted(names.items()) if len(ids) > 1],
            by_snapshots=sorted(bookmaker_report, key=lambda r: (-r['snapshots_count'], r['bookmaker_id'])),
            by_matches=[r['bookmaker_id'] for r in sorted(bookmaker_report, key=lambda r: (-r['matches_count'], r['bookmaker_id']))]),
        markets=[dict(provider_bet_id=k[0], provider_bet_name=k[1], **counts(v)) for k, v in sorted(markets.items())],
        targets={t: dict(available_snapshot_matches=len(available_matches), **coverage_report(coverage[t]),
            sets={k: sets[t][k] for k in sorted(set(sets[t]) | {'complete_sets', 'incomplete_sets', 'duplicate_selection', 'missing_selection', 'nonpositive_overround_sets', 'invalid_prices', 'invalid_price_sets'})},
            no_vig=dict(method=NO_VIG_METHOD, overround_quantiles=quantiles(overrounds[t]),
                invalid_overround_sets=0, complete_sets=len(overrounds[t])),
            readiness='PARTIAL_MARKET_COVERAGE' if coverage[t]['complete']['snapshots'] else 'NOT_READY_NO_COMPLETE_SETS',
            readiness_note='Descriptive candidates only; provider semantics and decision-time policy require review.') for t in TARGETS},
        reason_counts=dict(sorted(failures.items())), verdict='COLLECTOR_SEMANTICS_BLOCKING',
        safety=dict(holdout_2025='UNTOUCHED', outcome_access=False, provider_api_requests=0,
                    database_writes=0, production_normalization=False, profitability_analysis=False))
