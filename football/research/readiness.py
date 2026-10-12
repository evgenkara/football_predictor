"""Read-only, deterministic adequacy evidence; never fits or evaluates a model."""
from collections import Counter, defaultdict
from datetime import timedelta
from statistics import median

from football.research.cohort import build, chronological_split, digest, distribution, dt
from football.research.eras import POST_A5_AT, BOUNDARY_PROVENANCE, research_era

POLICY_VERSION = 'bv002b2-v1'
LABEL_LAG_HOURS = 48
HORIZONS = ('6-8', '8-12', '12-18', '18-24', '24-30')
OUTCOMES = ('HOME', 'DRAW', 'AWAY')
MARKETS = ('1X2', 'OU25', 'BTTS')
CONSENSUS_VERSION = 'proportional-devig-component-median-renormalized-v1'


def ratio(a, b):
    return a / b if b else None


def week_start(value):
    value = dt(value).replace(hour=0, minute=0, second=0, microsecond=0)
    return value - timedelta(days=value.weekday())


def first_full_week():
    start = week_start(POST_A5_AT)
    return start if start == POST_A5_AT else start + timedelta(days=7)


def consensus(markets, market='1X2'):
    """Odds only. Input is complete normalized markets for ONE match."""
    selected = sorted((m for m in markets if m['market'] == market), key=lambda m: m['bookmaker_id'])
    if not selected:
        return None
    if len({m['bookmaker_id'] for m in selected}) != len(selected):
        raise ValueError('Duplicate bookmaker')
    outcomes = selected[0]['outcomes']
    from football.research.odds import probabilities
    fair = []
    for m in selected:
        if m['outcomes'] != outcomes:
            raise ValueError('Inconsistent outcome order')
        fair.append(probabilities([m['odds'][o] for o in outcomes])['fair'])
    components = [median(p[i] for p in fair) for i in range(len(outcomes))]
    total = sum(components)
    return dict(version=CONSENSUS_VERSION, bookmakers=len(selected),
                probabilities=dict(zip(outcomes, (p / total for p in components))))


def metrics(rows):
    included = [r for r in rows if r['reason'] == 'INCLUDED']
    n = len(included)
    leagues = Counter(str(r['tournament_id']) for r in included)
    ordered = sorted(leagues.values(), reverse=True)
    books = Counter(m['bookmaker_id'] for r in included for m in r['markets'] if m['market'] == '1X2')
    counts = [sum(m['market'] == '1X2' for m in r['markets']) for r in included]
    labels = Counter(r['outcome']['label_1x2'] for r in included)
    exclusions = Counter(r['reason'] for r in rows if r['reason'] != 'INCLUDED')
    return dict(
        considered=len(rows), included=n, inclusion_rate=ratio(n, len(rows)),
        finished=sum(r['status'] == 'finished' for r in rows),
        trustworthy_outcomes=sum(r['outcome_available'] for r in rows),
        outcome_completeness=ratio(sum(r['outcome_available'] for r in rows), len(rows)),
        complete_markets={market: dict(matches=sum(market in r['market_availability'] for r in included),
            bookmaker_markets=sum(m['market'] == market for r in included for m in r['markets'])) for market in MARKETS},
        outcomes={o: dict(count=labels[o], rate=ratio(labels[o], n)) for o in OUTCOMES},
        horizons={h: sum(r['horizon'] == h for r in included) for h in HORIZONS},
        leagues=dict(represented=len(leagues), largest=max(ordered, default=0),
            top5_share=ratio(sum(ordered[:5]), n), top10_share=ratio(sum(ordered[:10]), n),
            hhi=sum((c/n)**2 for c in ordered) if n else None,
            **{f'at_least_{limit}': sum(c >= limit for c in ordered) for limit in (5,25,50,100)}),
        bookmakers=dict(represented=len(books), per_match=distribution(counts),
            at_least3_rate=ratio(sum(c >= 3 for c in counts), n),
            at_least5_rate=ratio(sum(c >= 5 for c in counts), n),
            exposures=dict(sorted(books.items())), largest_exposure_share=ratio(max(books.values(), default=0), sum(books.values())),
            exposure_hhi=sum((c/sum(books.values()))**2 for c in books.values()) if books else None),
        overround=distribution([m['overround'] for r in included for m in r['markets'] if m['market'] == '1X2']),
        exclusions=dict(sorted(exclusions.items())),
        all_exclusions=dict(sorted(Counter(k for r in rows for k in r['exclusion_reasons']).items())),
        rejected_markets=dict(sorted(Counter(m['reason'] for r in rows for m in r['rejected_markets']).items())))


def stability(weeks):
    comparisons = []
    for before, after in zip(weeks, weeks[1:]):
        a, b = before['metrics'], after['metrics']
        deltas, flags = {}, []
        def compare(name, x, y, threshold):
            delta = y-x if x is not None and y is not None else None
            deltas[name] = dict(delta=delta, review_threshold=threshold)
            if delta is not None and abs(delta) > threshold:
                flags.append(name)
        compare('inclusion_rate', a['inclusion_rate'], b['inclusion_rate'], .10)
        for o in OUTCOMES:
            compare('outcome_'+o, a['outcomes'][o]['rate'], b['outcomes'][o]['rate'], .10)
        for stat in ('mean', 'median'):
            compare('overround_'+stat, a['overround'].get(stat), b['overround'].get(stat), .02)
            compare('bookmakers_'+stat, a['bookmakers']['per_match'].get(stat), b['bookmakers']['per_match'].get(stat), 1.5)
        compare('league_top5', a['leagues']['top5_share'], b['leagues']['top5_share'], .10)
        for h in HORIZONS:
            compare('horizon_'+h, ratio(a['horizons'][h], a['included']), ratio(b['horizons'][h], b['included']), .15)
        for reason in sorted(set(a['exclusions']) | set(b['exclusions'])):
            compare(reason, ratio(a['exclusions'].get(reason, 0), a['considered']),
                    ratio(b['exclusions'].get(reason, 0), b['considered']), .10)
        comparisons.append(dict(before=before['start'], after=after['start'], deltas=deltas, review_flags=flags,
                                sufficient_support=min(a['included'], b['included']) >= 100))
    return comparisons


def split_readiness(rows, start, validation_at, test_at, end, market='1X2'):
    """Evaluate half-open intervals, purging late labels; return IDs only on GO."""
    start, validation_at, test_at, end = map(dt, (start, validation_at, test_at, end))
    if not POST_A5_AT <= start < validation_at < test_at < end:
        raise ValueError('Require post-A5 start < validation < test < end')
    selected = [r for r in rows if r['reason'] == 'INCLUDED' and start <= dt(r['decision_at']) < end]
    if len({r['match_id'] for r in selected}) != len(selected):
        raise ValueError('Duplicate split identity')
    partitions = chronological_split(selected, validation_at, test_at)
    # Test labels must also exist before its evidence endpoint.
    late = [r for r in partitions['TEST'] if dt(r['outcome']['observed_updated_at']) >= end]
    partitions['TEST'] = [r for r in partitions['TEST'] if r not in late]
    partitions['PURGED'].extend(late)
    reports, blockers = {}, []
    for name in ('TRAIN', 'VALIDATION', 'TEST'):
        m = metrics(partitions[name]); reports[name] = m
        label_key, classes = {'1X2': ('label_1x2', OUTCOMES), 'OU25': ('label_ou25', ('OVER','UNDER')),
                              'BTTS': ('label_btts', ('YES','NO'))}[market]
        market_labels = Counter(r['outcome'][label_key] for r in partitions[name])
        market_books = [sum(b['market']==market for b in r['markets']) for r in partitions[name]]
        m['partition_market_support'] = dict(market=market, outcomes={o:market_labels[o] for o in classes},
            at_least3_bookmakers_rate=ratio(sum(n>=3 for n in market_books), len(market_books)))
        limits = dict(sample=1600 if name == 'TRAIN' else 400, outcome=200 if name == 'TRAIN' else 100)
        checks = dict(sample=m['included'] >= limits['sample'],
                      outcomes=all(market_labels[o] >= limits['outcome'] for o in classes),
                      leagues=m['leagues']['at_least_5'] >= 20,
                      bookmakers=(m['partition_market_support']['at_least3_bookmakers_rate'] or 0) >= .8)
        blockers.extend(f'{name}:{k}' for k,v in checks.items() if not v)
    return dict(ready=not blockers, blockers=blockers, partitions=reports, purged=len(partitions['PURGED']),
                bounds=[t.isoformat() for t in (start,validation_at,test_at,end)],
                split_ids={k:[r['match_id'] for r in v] for k,v in partitions.items()} if not blockers else None)


def audit(source):
    cutoff = dt(source['as_of'])
    mature_kickoff = cutoff - timedelta(hours=LABEL_LAG_HOURS)
    # A decision week allows max 30h to kickoff plus 48h label maturation.
    mature_decision = mature_kickoff - timedelta(hours=30)
    rows, full = build(source)
    if cutoff < POST_A5_AT:
        raise ValueError('Readiness cutoff precedes A5 activation')
    captured = [r for r in rows if research_era(r['decision_at']) == 'POST_A5' and dt(r['decision_at']) <= cutoff]
    unobserved = [r for r in rows if r['decision_at'] is None and r['first_selected_at']
                  and POST_A5_AT <= dt(r['first_selected_at']) <= cutoff]
    population = captured + unobserved
    def anchor(r):
        return dt(r['decision_at'] or r['first_selected_at'])
    def mature(r):
        return max(dt(r['kickoff']), dt(r['canonical_kickoff'])) <= mature_kickoff
    matured = [r for r in population if mature(r)]
    included = [r for r in matured if r['reason'] == 'INCLUDED']
    overall = metrics(matured)
    clean_captured = [r for r in captured if r['clean_available_odds']]
    capture_coverage = dict(clean_available=len(clean_captured),
        horizons={h:sum(r['horizon']==h for r in clean_captured) for h in HORIZONS},
        markets={m:dict(matches=sum(m in r['market_availability'] for r in clean_captured),
                        bookmaker_markets=sum(m==b['market'] for r in clean_captured for b in r['markets'])) for m in MARKETS},
        quality_exclusions=dict(sorted(Counter(k for r in population for k in r['exclusion_reasons']
            if k not in ('EXCLUDE_NO_FINAL_OUTCOME','EXCLUDE_UNSUITABLE_OUTCOME')).items())))
    weeks = []
    start = week_start(POST_A5_AT)
    while start <= cutoff:
        end = start + timedelta(days=7)
        bucket = [r for r in population if start <= anchor(r) < end]
        completed = start >= POST_A5_AT and end <= mature_decision
        weeks.append(dict(start=start.isoformat(), end=end.isoformat(),
                          state='COMPLETED' if completed else 'PARTIAL_ACTIVATION' if start < POST_A5_AT else 'MATURING' if end <= cutoff else 'CURRENT_PARTIAL',
                          captured_or_selected=len(bucket), pending_maturity=sum(not mature(r) for r in bucket),
                          metrics=metrics([r for r in bucket if mature(r)])))
        start = end
    completed = [w for w in weeks if w['state'] == 'COMPLETED']
    comparisons = stability(completed)
    days = defaultdict(list)
    for r in matured:
        days[anchor(r).date().isoformat()].append(r)
    times = [dt(r['decision_at']) for r in included]
    kickoffs = [dt(r['kickoff']) for r in included]
    span = (max(times)-min(times)).total_seconds()/86400 if times else 0
    elapsed_days = max(0, (mature_decision-first_full_week()).total_seconds()/86400)
    # Rolling last 12 completed weeks; no fitted or outcome-selected cut dates.
    end = dt(completed[-1]['end']) if completed else first_full_week()
    split_start = max(first_full_week(), end-timedelta(weeks=12))
    validation_at, test_at = split_start+timedelta(weeks=8), split_start+timedelta(weeks=10)
    split_end = split_start+timedelta(weeks=12)
    splits = split_readiness(included, split_start, validation_at, test_at, split_end)
    if end < split_end:
        splits['ready'] = False
        splits['blockers'].insert(0, 'Partition calendar periods have not matured')
        splits['split_ids'] = None
    def criterion(name, actual, required, passed):
        return dict(name=name, actual=actual, required=required, passed=bool(passed))
    shared = [
        criterion('clean_labelled_sample', len(included), 400, len(included)>=400),
        criterion('outcome_support', {o:overall['outcomes'][o]['count'] for o in OUTCOMES}, 'each >=50', all(overall['outcomes'][o]['count']>=50 for o in OUTCOMES)),
        criterion('league_diversity', overall['leagues']['represented'], '>=10; top5 <=80%', overall['leagues']['represented']>=10 and (overall['leagues']['top5_share'] or 0)<=.8),
        criterion('bookmaker_diversity', overall['bookmakers']['at_least3_rate'], '>=80% with >=3 complete 1X2 books', (overall['bookmakers']['at_least3_rate'] or 0)>=.8),
        criterion('capture_diversity', overall['horizons'], '>=3 buckets with >=25', sum(v>=25 for v in overall['horizons'].values())>=3),
        criterion('primary_market_completeness', ratio(overall['complete_markets']['1X2']['matches'], len(included)), '100% primary rows have complete 1X2', bool(included) and overall['complete_markets']['1X2']['matches']==len(included)),
        criterion('outcome_completeness', overall['outcome_completeness'], '>=90% matured candidates', (overall['outcome_completeness'] or 0)>=.9),
    ]
    descriptive = shared + [criterion('calendar_span_days', span, 14, span>=14),
                            criterion('completed_weeks', len(completed), 2, len(completed)>=2)]
    recent = comparisons[-3:]
    stable = len(recent)==3 and all(c['sufficient_support'] and not c['review_flags'] for c in recent)
    model = shared + [criterion('calendar_span_days', span, 77, span>=77),
                     criterion('completed_weeks', len(completed), 12, len(completed)>=12),
                     criterion('weekly_stability', [dict(after=c['after'],flags=c['review_flags'],supported=c['sufficient_support']) for c in recent], 'last 4 weeks: >=100 each; no large adjacent shifts', stable),
                     criterion('chronological_partitions', splits['blockers'], '8/2/2 full weeks with partition support', splits['ready'])]
    blockers = [c['name'] for c in model if not c['passed']]
    state = 'MODEL_EXPERIMENT_READY' if not blockers else 'DESCRIPTIVE_READY' if all(c['passed'] for c in descriptive) else 'ACCUMULATING'
    market_readiness = {}
    for market in MARKETS:
        eligible = [r for r in included if market in r['market_availability']]
        exposure = Counter(m['bookmaker_id'] for r in eligible for m in r['markets'] if m['market']==market)
        consensus_n = sum(sum(m['market']==market for m in r['markets'])>=3 for r in eligible)
        market_splits = split_readiness(eligible, split_start, validation_at, test_at, split_end, market=market)
        market_partition_coverage = {name: ratio(market_splits['partitions'][name]['included'], splits['partitions'][name]['included'])
                                     for name in ('TRAIN','VALIDATION','TEST')}
        market_readiness[market] = dict(partition_coverage=market_partition_coverage, matches=len(eligible), complete_bookmaker_markets=sum(exposure.values()),
            per_bookmaker_matches=dict(sorted(exposure.items())),
            bookmaker_descriptive_ready={b:n>=100 and len({week_start(r['decision_at']) for r in eligible
                if any(m['market']==market and m['bookmaker_id']==b for m in r['markets'])
                and any(w['start']==week_start(r['decision_at']).isoformat() for w in completed)})>=2
                for b,n in sorted(exposure.items())},
            consensus_matches_at_least3=consensus_n,
            consensus_descriptive_ready=consensus_n>=400 and all(c['passed'] for c in descriptive),
            global_calibration_experiment_ready=not blockers and market_splits['ready'] and consensus_n>=2400
                and all((v or 0)>=.9 for v in market_partition_coverage.values()))
    return dict(policy_version=POLICY_VERSION, cohort_policy_version=full['cohort_version'], evidence_cutoff=cutoff.isoformat(),
        label_lag_hours=LABEL_LAG_HOURS, matured_kickoff_through=mature_kickoff.isoformat(),
        post_a5_boundary=POST_A5_AT.isoformat(), boundary_provenance=BOUNDARY_PROVENANCE,
        cohort_sha256=digest(included), source_sha256=full['source_sha256'],
        full_descriptive_counts={k:full[k] for k in ('total_candidates','included','labels','complete_markets')},
        post_a5_candidates=len(population), decision_captured=len(captured),
        unobserved_post_a5_selections=len(unobserved), unclassifiable_decisions=sum(r['research_era']=='INVALID_DECISION' for r in rows),
        all_post_a5_finished=sum(r['status']=='finished' for r in population),
        all_post_a5_trustworthy_outcomes=sum(r['outcome_available'] for r in population),
        all_post_a5_included_before_maturation=sum(r['reason']=='INCLUDED' for r in population),
        pending_maturity=len(population)-len(matured), capture_coverage=capture_coverage, overall=overall,
        time=dict(captured_decision_range=[min(dt(r['decision_at']) for r in captured).isoformat(), max(dt(r['decision_at']) for r in captured).isoformat()] if captured else [],
                  captured_kickoff_range=[min(dt(r['kickoff']) for r in captured).isoformat(), max(dt(r['kickoff']) for r in captured).isoformat()] if captured else [],
                  earliest_decision=min(times).isoformat() if times else None, latest_decision=max(times).isoformat() if times else None,
                  earliest_kickoff=min(kickoffs).isoformat() if kickoffs else None, latest_kickoff=max(kickoffs).isoformat() if kickoffs else None,
                  calendar_span_days=span, distinct_days=len({t.date() for t in times}), completed_weeks=len(completed)),
        daily={d:metrics(rs) for d,rs in sorted(days.items())}, weeks=weeks, weekly_stability=comparisons,
        market_readiness=market_readiness, consensus_version=CONSENSUS_VERSION,
        criteria=dict(DESCRIPTIVE_READY=descriptive, MODEL_EXPERIMENT_READY=model),
        readiness_state=state, model_experiments='GO' if not blockers else 'NO-GO', blocking_criteria=blockers,
        temporal_split=splits,
        volume=dict(completed_week_clean_rows_per_day=ratio(sum(w['metrics']['included'] for w in completed), 7*len(completed)),
                    completed_week_clean_rows_per_week=ratio(sum(w['metrics']['included'] for w in completed),len(completed)),
                    mature_full_week_calendar_days=elapsed_days),
        next_review='Review at >=4 completed, label-mature post-A5 UTC weeks; model gate requires >=12 and all support/stability/partition criteria',
        integrity=dict(no_database_writes=True, no_provider_calls=True, no_model_fitting=True))
