"""BV-002B1 policy v1: frozen decision at actual successful capture, labels separate."""
from collections import Counter, defaultdict
from datetime import datetime, timezone
import hashlib
import json
import math
from statistics import mean, median

from football.research.odds import normalize_markets
from football.research.eras import POST_A5_AT, research_era, filter_decisions

POLICY_VERSION = 'bv002b1-v1'
REASONS = (
    'EXCLUDE_DUPLICATE_IDENTITY', 'EXCLUDE_PROVENANCE_QUARANTINE',
    'EXCLUDE_FIXTURE_IDENTITY_CONFLICT', 'EXCLUDE_KICKOFF_CONFLICT',
    'EXCLUDE_PROVENANCE_INVALID', 'EXCLUDE_TEMPORAL_INVALID',
    'EXCLUDE_UNSUPPORTED_COVERAGE', 'EXCLUDE_UNKNOWN_ATTEMPT_STATUS',
    'EXCLUDE_FAILED_ATTEMPT', 'EXCLUDE_LEGACY_NO_FIRST_OBSERVATION',
    'EXCLUDE_NO_AVAILABLE_ODDS', 'EXCLUDE_UNSUITABLE_OUTCOME',
    'EXCLUDE_NO_FINAL_OUTCOME', 'EXCLUDE_MALFORMED_MARKET', 'EXCLUDE_INCOMPLETE_1X2',
)


def dt(value):
    value = datetime.fromisoformat(value) if isinstance(value, str) else value
    if value is None or value.tzinfo is None:
        raise ValueError('timezone-aware timestamp required')
    return value.astimezone(timezone.utc)


def digest(value):
    # Same canonical JSON bytes as json.dumps(...).encode(), but streamed
    # directly into SHA256 instead of materializing one huge string + bytes.
    sha = hashlib.sha256()
    encoder = json.JSONEncoder(
        sort_keys=True,
        separators=(',', ':'),
        allow_nan=False,
    )
    for chunk in encoder.iterencode(value):
        sha.update(chunk.encode())
    return sha.hexdigest()


def horizon(hours):
    for low, high in ((6, 8), (8, 12), (12, 18), (18, 24), (24, 30)):
        if low <= hours < high or hours == high == 30:
            return f'{low}-{high}'
    return 'OUTSIDE_OR_MISSING'


def outcome(match, fixture_id, as_of):
    """Only ordinary FT with agreeing canonical/goals/fulltime scores in v1."""
    raw = match['raw_data'].get('api_football', {})
    fixture = raw.get('fixture', {})
    status = fixture.get('status', {})
    if match['status'] in ('abandoned', 'cancelled', 'awarded', 'postponed'):
        return None, 'EXCLUDE_UNSUITABLE_OUTCOME'
    if status.get('short') in ('AET', 'PEN', 'ABD', 'CANC', 'AWD', 'WO', 'PST', 'SUSP', 'INT'):
        return None, 'EXCLUDE_UNSUITABLE_OUTCOME'
    if match['status'] != 'finished' or status.get('short') != 'FT':
        return None, 'EXCLUDE_NO_FINAL_OUTCOME'
    if dt(match['updated_at']) > as_of or dt(match['start_timestamp']) >= as_of:
        return None, 'EXCLUDE_NO_FINAL_OUTCOME'
    if str(fixture.get('id')) != fixture_id or dt(fixture.get('date')) != dt(match['start_timestamp']):
        return None, 'EXCLUDE_UNSUITABLE_OUTCOME'
    for side in ('home', 'away'):
        if not match.get(f'provider_{side}_team_id') or str(raw.get('teams', {}).get(side, {}).get('id')) != match[f'provider_{side}_team_id']:
            return None, 'EXCLUDE_UNSUITABLE_OUTCOME'
    league = raw.get('league', {})
    if (str(league.get('id')) != match.get('provider_league_id')
            or f"{league.get('id')}:{league.get('season')}" != match.get('provider_season_id')):
        return None, 'EXCLUDE_UNSUITABLE_OUTCOME'
    # Friendlies and nonstandard durations lack a reliable format dimension.
    if 'friendl' in match['tournament_name'].lower() or status.get('elapsed') != 90:
        return None, 'EXCLUDE_UNSUITABLE_OUTCOME'
    score = raw.get('score', {})
    if any(v is not None for part in ('extratime', 'penalty') for v in (score.get(part) or {}).values()):
        return None, 'EXCLUDE_UNSUITABLE_OUTCOME'
    home, away = match['home_score'], match['away_score']
    if any(type(v) is not int or v < 0 for v in (home, away)):
        return None, 'EXCLUDE_NO_FINAL_OUTCOME'
    if any(raw.get('goals', {}).get(k) != v or score.get('fulltime', {}).get(k) != v
           for k, v in [('home', home), ('away', away)]):
        return None, 'EXCLUDE_UNSUITABLE_OUTCOME'
    return dict(label_1x2='HOME' if home > away else 'AWAY' if away > home else 'DRAW',
                regulation_home=home, regulation_away=away, label_ou25='OVER' if home+away > 2 else 'UNDER',
                label_btts='YES' if home and away else 'NO', source='Match.raw_data.api_football',
                observed_updated_at=match['updated_at']), None


def provenance(snapshot, match, fixture_id, state):
    reasons = []
    if snapshot['fixture_id'] != fixture_id or not fixture_id:
        reasons.append('EXCLUDE_FIXTURE_IDENTITY_CONFLICT')
    kickoff = dt(snapshot['kickoff'])
    if kickoff != dt(match['start_timestamp']) or (state and dt(state['selected_kickoff']) != kickoff):
        reasons.append('EXCLUDE_KICKOFF_CONFLICT')
    if state and state['fixture_id'] != fixture_id:
        reasons.append('EXCLUDE_FIXTURE_IDENTITY_CONFLICT')
    raw = snapshot['raw_data']
    if snapshot.get('snapshot_label') != 'T24':
        reasons.append('EXCLUDE_PROVENANCE_INVALID')
    try:
        pages = raw.get('pages', [raw])
        count, bets, books = 0, 0, set()
        if not pages:
            raise ValueError('empty pages')
        for number, page in enumerate(pages, 1):
            paging = page.get('paging') or {}
            if int(paging.get('current') or 1) != number or int(paging.get('total') or 1) != len(pages):
                raise ValueError('pagination')
            if page.get('errors'):
                raise ValueError('provider errors')
            for item in page['response']:
                count += 1
                league = item.get('league', {})
                if (str(league.get('id')) != match.get('provider_league_id')
                        or f"{league.get('id')}:{league.get('season')}" != match.get('provider_season_id')):
                    reasons.append('EXCLUDE_PROVENANCE_INVALID')
                if str(item['fixture']['id']) != fixture_id:
                    reasons.append('EXCLUDE_FIXTURE_IDENTITY_CONFLICT')
                if dt(item['fixture']['date']) != kickoff:
                    reasons.append('EXCLUDE_KICKOFF_CONFLICT')
                for book in item['bookmakers']:
                    books.add(book.get('id') or book.get('name'))
                    bets += len(book['bets'])
        if bool(count) != snapshot['available'] or (len(books), bets) != (snapshot['bookmaker_count'], snapshot['bet_count']):
            raise ValueError('counts')
    except (KeyError, TypeError, ValueError, AttributeError):
        reasons.append('EXCLUDE_PROVENANCE_INVALID')
    return reasons


def classify(candidate, as_of, duplicate=False):
    match, snapshots, state = candidate['match'], candidate['snapshots'], candidate['state']
    mappings = candidate['fixture_ids']
    snapshot_count = candidate.get('snapshot_count', len(snapshots))
    fixture_id = mappings[0] if len(mappings) == 1 else ''
    reasons = []
    if duplicate or snapshot_count > 1:
        reasons.append('EXCLUDE_DUPLICATE_IDENTITY')
    if not fixture_id:
        reasons.append('EXCLUDE_FIXTURE_IDENTITY_CONFLICT')
    if state and state['quarantined_at']:
        reasons.append('EXCLUDE_PROVENANCE_QUARANTINE')
    snapshot = snapshots[0] if snapshot_count == 1 and len(snapshots) == 1 else None
    markets, rejects, hours = [], [], None
    if snapshot:
        try:
            reasons.extend(provenance(snapshot, match, fixture_id, state))
            kickoff, captured = dt(snapshot['kickoff']), dt(snapshot['captured_at'])
            hours = (kickoff-captured).total_seconds()/3600
            stored_hours = snapshot['hours_to_kickoff']
            if (captured >= kickoff or captured > as_of or not 6 <= hours <= 30
                    or not math.isfinite(stored_hours) or abs(hours-stored_hours) > 1e-6
                    or snapshot.get('source_updated_at') and dt(snapshot['source_updated_at']) > captured):
                reasons.append('EXCLUDE_TEMPORAL_INVALID')
        except (ValueError, TypeError, KeyError, OverflowError):
            reasons.append('EXCLUDE_TEMPORAL_INVALID')
        if snapshot['available']:
            markets, rejects = normalize_markets(snapshot['raw_data'])
    if state and state['coverage_supported'] is False:
        reasons.append('EXCLUDE_UNSUPPORTED_COVERAGE')
    if not snapshot or not snapshot['available']:
        if not snapshot and state:
            if state['attempt_started_at'] and not state['first_attempted_at']:
                reasons.append('EXCLUDE_UNKNOWN_ATTEMPT_STATUS')
            elif state['first_attempted_at']:
                reasons.append('EXCLUDE_FAILED_ATTEMPT')
            elif dt(state['first_seen_at']) < POST_A5_AT:
                reasons.append('EXCLUDE_LEGACY_NO_FIRST_OBSERVATION')
        reasons.append('EXCLUDE_NO_AVAILABLE_ODDS')
    try:
        label, label_reason = outcome(match, fixture_id, as_of)
    except (ValueError, TypeError, KeyError, AttributeError):
        label, label_reason = None, 'EXCLUDE_UNSUITABLE_OUTCOME'
    if label_reason:
        reasons.append(label_reason)
    complete_1x2 = [m for m in markets if m['market'] == '1X2']
    if not complete_1x2:
        if any(r.get('market') == '1X2' and r['reason'] != 'INCOMPLETE_MARKET' for r in rejects):
            reasons.append('EXCLUDE_MALFORMED_MARKET')
        reasons.append('EXCLUDE_INCOMPLETE_1X2')
    reasons = [r for r in REASONS if r in reasons]
    clean = bool(snapshot and snapshot['available'] and not any(r in reasons for r in REASONS[:7]))
    raw_books = {}
    if clean:
        raw = snapshot['raw_data']
        for p in raw.get('pages', [raw]):
            for item in p['response']:
                for b in item['bookmakers']:
                    raw_books[str(b.get('id'))] = b.get('name')
    return dict(raw_bookmakers=raw_books, match_id=match['id'], fixture_id=fixture_id, provider='api_football',
                tournament_id=match['tournament_id'], tournament=match['tournament_name'],
                season_id=match['season_id'], season=match['season_name'], country=match['country'],
                home_team=match['home_team'], away_team=match['away_team'],
                canonical_kickoff=match['start_timestamp'], kickoff=snapshot['kickoff'] if snapshot else match['start_timestamp'],
                snapshot_id=snapshot['id'] if snapshot else None,
                decision_at=snapshot['captured_at'] if snapshot else None,
                research_era=research_era(snapshot['captured_at'] if snapshot else None),
                first_selected_at=state['first_seen_at'] if state else None,
                captured_at=snapshot['captured_at'] if snapshot else None, hours_to_kickoff=hours,
                horizon=horizon(hours) if hours is not None else 'OUTSIDE_OR_MISSING',
                status=match['status'], outcome=label, outcome_available=label is not None,
                clean_available_odds=clean, provenance_state='CLEAN' if clean else 'EXCLUDED_OR_UNOBSERVED',
                exclusion_reasons=reasons, reason=reasons[0] if reasons else 'INCLUDED',
                market_availability=sorted({m['market'] for m in markets}),
                bookmaker_availability=sorted({m['bookmaker_id'] for m in markets}),
                markets=markets, rejected_markets=rejects,
                source_candidate_sha256=digest(candidate))


def chronological_split(rows, validation_at, test_at):
    """Future fixed UTC decision cutoffs; ties stay together. Never randomize."""
    validation_at, test_at = dt(validation_at), dt(test_at)
    if validation_at >= test_at:
        raise ValueError('validation must precede test')
    output = dict(TRAIN=[], VALIDATION=[], TEST=[], PURGED=[])
    for row in sorted(rows, key=lambda r: (dt(r['decision_at']), r['match_id'])):
        t = dt(row['decision_at'])
        partition = 'TRAIN' if t < validation_at else 'VALIDATION' if t < test_at else 'TEST'
        label_time = (row.get('outcome') or {}).get('observed_updated_at')
        cutoff = validation_at if partition == 'TRAIN' else test_at if partition == 'VALIDATION' else None
        if not label_time or cutoff and dt(label_time) >= cutoff:
            partition = 'PURGED'
        output[partition].append(row)
    return output


def distribution(values):
    if not values:
        return dict(count=0)
    values = sorted(values)
    def percentile(q):
        pos = (len(values)-1)*q
        lo = int(pos)
        return values[lo] + (values[min(lo+1, len(values)-1)]-values[lo])*(pos-lo)
    return dict(count=len(values), mean=mean(values), median=median(values), min=values[0], max=values[-1],
                **{f'p{p}': percentile(p/100) for p in (10, 25, 75, 90)})


def summarize(rows):
    included = [r for r in rows if r['reason'] == 'INCLUDED']
    clean = [r for r in rows if r['clean_available_odds']]
    def coverage(items):
        return dict(considered=len(items), included=sum(r['reason']=='INCLUDED' for r in items),
                    excluded=sum(r['reason']!='INCLUDED' for r in items),
                    clean_odds=sum(r['clean_available_odds'] for r in items),
                    complete_1x2=sum(r['clean_available_odds'] and '1X2' in r['market_availability'] for r in items),
                    provenance_excluded=sum(any('PROVENANCE' in k or 'CONFLICT' in k for k in r['exclusion_reasons']) for r in items))
    breakdowns = {}
    for dimension in ('tournament', 'country', 'season', 'horizon', 'kickoff_date', 'kickoff_hour'):
        groups = defaultdict(list)
        for r in rows:
            key = r['kickoff'][:10] if dimension=='kickoff_date' else dt(r['kickoff']).strftime('%H') if dimension=='kickoff_hour' else r[dimension]
            if dimension == 'tournament':
                key = f"{r['tournament_id']}:{key}"
            if dimension == 'season':
                key = f"{r['season_id']}:{key}"
            groups[str(key)].append(r)
        breakdowns[dimension] = {k:coverage(v) for k,v in sorted(groups.items())}
    books = defaultdict(lambda: dict(name='', clean_matches=set(), included_matches=set(), leagues=Counter(), complete_1x2=0))
    for r in clean:
        for bid, name in r['raw_bookmakers'].items():
            books[bid]['name'] = name
            books[bid]['clean_matches'].add(r['match_id'])
        for m in r['markets']:
            b = books[m['bookmaker_id']]
            b['name'] = m['bookmaker_name']
            b['clean_matches'].add(r['match_id'])
            if m['market']=='1X2':
                b['complete_1x2'] += 1
                if r['reason']=='INCLUDED':
                    b['included_matches'].add(r['match_id'])
                    b['leagues'][f"{r['tournament_id']}:{r['tournament']}"] += 1
    book_report = {bid:dict(name=b['name'],clean_matches=len(b['clean_matches']),
                           included_matches=len(b['included_matches']), complete_1x2=b['complete_1x2'],
                           leagues=dict(b['leagues'])) for bid,b in sorted(books.items())}
    counts = sorted(Counter(r['tournament_id'] for r in included).values(),reverse=True)
    n = len(included)
    bookmaker_counts = [sum(m['market']=='1X2' for m in r['markets']) for r in included]
    exposures = [b['included_matches'] for b in book_report.values()]
    total_exposures = sum(exposures)
    concentration = dict(top5_leagues_share=sum(counts[:5])/n if n else None,
                         top10_leagues_share=sum(counts[:10])/n if n else None,
                         league_hhi=sum((c/n)**2 for c in counts) if n else None,
                         bookmaker_exposure_hhi=sum((c/total_exposures)**2 for c in exposures) if total_exposures else None,
                         one_bookmaker_pct=100*sum(c==1 for c in bookmaker_counts)/n if n else None,
                         at_least3_bookmakers_pct=100*sum(c>=3 for c in bookmaker_counts)/n if n else None,
                         at_least5_bookmakers_pct=100*sum(c>=5 for c in bookmaker_counts)/n if n else None)
    finished = [r for r in rows if r['status']=='finished']
    return dict(finished_funnel=dict(considered=len(finished), any_snapshot=sum(r['snapshot_id'] is not None for r in finished),
                                    clean_available=sum(r['clean_available_odds'] for r in finished),
                                    valid_outcome=sum(r['outcome_available'] for r in finished),
                                    clean_complete_1x2=sum(r['clean_available_odds'] and '1X2' in r['market_availability'] for r in finished),
                                    included=n),
                overround_included_1x2=distribution([m['overround'] for r in included for m in r['markets'] if m['market']=='1X2']),
                league_count=len(counts), season_count=len({r['season_id'] for r in included}),
                total_candidates=len(rows), total_finished_considered=sum(r['status']=='finished' for r in rows),
                any_snapshot=sum(r['snapshot_id'] is not None for r in rows), clean_available_snapshots=len(clean),
                valid_final_outcomes=sum(r['outcome_available'] for r in rows),included=n, excluded=len(rows)-n,
                exclusion_reason_counts=dict(sorted(Counter(r['reason'] for r in rows if r['reason']!='INCLUDED').items())),
                all_reason_counts=dict(sorted(Counter(k for r in rows for k in r['exclusion_reasons']).items())),
                complete_markets={m:dict(clean_matches=sum(m in r['market_availability'] for r in clean),
                                        included_matches=sum(m in r['market_availability'] for r in included)) for m in ('1X2','OU25','BTTS')},
                included_horizons=dict(sorted(Counter(r['horizon'] for r in included).items())),
                labels=dict(Counter(r['outcome']['label_1x2'] for r in included)),
                kickoff_range=[min(r['kickoff'] for r in included),max(r['kickoff'] for r in included)] if n else [],
                decision_range=[min(r['decision_at'] for r in included),max(r['decision_at'] for r in included)] if n else [],
                breakdowns=breakdowns,bookmakers=book_report,bookmakers_per_included_match=distribution(bookmaker_counts),
                raw_bookmakers_per_clean_match=distribution([len(r['raw_bookmakers']) for r in clean]),
                concentration=concentration,
                overround_clean_1x2=distribution([m['overround'] for r in clean for m in r['markets'] if m['market']=='1X2']),
                overround_flagged_1x2=[dict(match_id=r['match_id'], **m) for r in clean for m in r['rejected_markets'] if m.get('market')=='1X2' and 'overround' in m],
                rejected_market_reasons=dict(Counter(m['reason'] for r in clean for m in r['rejected_markets'])),
                missing_outcomes=sum(not r['outcome_available'] for r in rows),
                temporal_invalid=sum('EXCLUDE_TEMPORAL_INVALID' in r['exclusion_reasons'] for r in rows))


def build(source, decision_after=None, decision_before=None, era=None):
    as_of = dt(source['as_of'])
    candidates = source['candidates']
    mids = Counter(c['match']['id'] for c in candidates)
    fids = Counter(fid for c in candidates for fid in c['fixture_ids'])
    # Compute integrity hash while the immutable source is still complete.
    # digest() is streaming, so this no longer allocates another source-sized
    # JSON string in memory.
    source_sha256 = digest(source)

    rows = {}
    for c in sorted(candidates,key=lambda c:c['match']['id']):
        mid = c['match']['id']
        duplicate = mids[mid]>1 or any(fids[fid]>1 for fid in c['fixture_ids'])
        row = classify(c, as_of, duplicate)
        if mid in rows and rows[mid] != row:
            raise ValueError('conflicting duplicate source candidate')
        rows[mid] = row

        # classify() has already consumed and hashed the complete candidate.
        # Release the two dominant JSON payloads before building subsequent
        # research structures.
        c['snapshots'].clear()
        c['match']['raw_data'] = None

    rows = filter_decisions(list(rows.values()), decision_after, decision_before, era)
    manifest = dict(cohort_version=POLICY_VERSION, as_of=source['as_of'], start=source['start'],
                    provider='api_football', capture_window_hours=[6,30], source_sha256=source_sha256,
                    decision_filters=dict(after=str(decision_after) if decision_after else None,
                                          before=str(decision_before) if decision_before else None, era=era),
                    rows_sha256=digest(rows), source_candidate_records=len(candidates), **summarize(rows))
    assert manifest['included']+manifest['excluded']==len(rows)
    assert sum(manifest['exclusion_reason_counts'].values())==manifest['excluded']
    manifest['integrity_checks'] = dict(unique_match_ids=len({r['match_id'] for r in rows})==len(rows),
                                      counts_reconcile=True, no_database_writes=True)
    return rows, manifest
