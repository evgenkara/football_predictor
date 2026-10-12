"""LFA P4 identities (offline), optional P5 live_match_details quality probe.

cd /data/projects/football_predictor
python manage.py shell < scripts/provider_audits/lfa_p4_p5_quality.py
LFA_PROBE=1 python manage.py shell < scripts/provider_audits/lfa_p4_p5_quality.py
"""
import getpass
import json
import os
import re
import time
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime, timezone
from difflib import SequenceMatcher
from pathlib import Path

from football.models import Match

roots = sorted(Path('artifacts/provider_audits').glob('lfa_p0_*'), reverse=True)
if not roots:
    raise SystemExit('Missing LFA P0 audit')
root = roots[0]
p2 = json.loads((root / 'lfa_p2_identity_audit.json').read_text(encoding='utf-8'))
p3 = json.loads((root / 'lfa_p3_reconciliation.json').read_text(encoding='utf-8'))
raw = defaultdict(list)
for fp in sorted(root.glob('[0-9][0-9]_matches.json')):
    data = json.loads(fp.read_text(encoding='utf-8')).get('data') or {}
    if data.get('timezone') != 'UTC' or not re.fullmatch(r'\d{4}-\d\d-\d\d', str(data.get('date'))):
        raise SystemExit('Unexpected date/timezone in ' + str(fp))
    for m in data.get('matches') or []:
        if isinstance(m, dict) and m.get('id'):
            raw[str(m['id'])].append((data['date'], m))

duplicates = {mid for mid, rows in raw.items() if len(rows) != 1}
seeds = p2.get('link_candidates') or []
extra = p3.get('extension_candidates') or []
source_links = []
for x in seeds:
    source_links.append((str(x['external_id']), int(x['canonical_id']), 'P2'))
for x in extra:
    source_links.append((str(x['external_id']), int(x['canonical_id']), 'P3'))

ids = [cid for _, cid, _ in source_links]
canonical = {
    r['id']: r for r in Match.objects.filter(pk__in=ids).values(
        'id', 'start_timestamp', 'home_team_id', 'away_team_id',
        'home_team__name', 'away_team__name', 'tournament_id',
        'home_score', 'away_score'
    )
}

# Independent leave-one-match-out consistency map trained ONLY on P2 seeds.
team_votes = defaultdict(list)
league_votes = defaultdict(list)
for x in seeds:
    mid, cid = str(x['external_id']), int(x['canonical_id'])
    if mid in duplicates or mid not in raw or cid not in canonical:
        continue
    m, c = raw[mid][0][1], canonical[cid]
    for side in ('home', 'away'):
        ext_team = (m.get(side) or {}).get('id')
        if ext_team is not None:
            team_votes[str(ext_team)].append((mid, c[f'{side}_team_id']))
    lid = (m.get('league') or {}).get('id')
    if lid is not None:
        league_votes[str(lid)].append((mid, c['tournament_id']))


def independent_state(votes, ext_id, current_mid, expected):
    seen = [v for mid, v in votes.get(str(ext_id), ()) if mid != current_mid]
    if not seen:
        return 'NO_INDEPENDENT_EVIDENCE'
    if expected is None:
        return 'UNRESOLVED'
    if any(v != expected for v in seen):
        return 'CONFLICT'
    return 'SUPPORTED_%s' % len(seen)


def score_num(x):
    try:
        if x is None or str(x).strip() == '':
            return None
        return int(x)
    except (ValueError, TypeError):
        return None


def norm(x):
    x = unicodedata.normalize('NFKD', str(x or '').lower())
    x = ''.join(c for c in x if not unicodedata.combining(c))
    return ' '.join(re.findall('[a-z0-9]+', x))


def sim(a, b):
    a, b = norm(a), norm(b)
    return SequenceMatcher(None, a, b).ratio() if a and b else 0

states = Counter()
issues = []
rows = []
targets = Counter(cid for _, cid, _ in source_links)
ext_counts = Counter(mid for mid, _, _ in source_links)
for mid, cid, method in source_links:
    problems = []
    if mid in duplicates:
        problems.append('DUPLICATE_ID_DATE')
    if ext_counts[mid] != 1 or targets[cid] != 1:
        problems.append('NOT_ONE_TO_ONE')
    if cid not in canonical or mid not in raw:
        problems.append('MISSING_ROW')
        states['REVIEW'] += 1
        issues.append({'external_id': mid, 'canonical_id': cid, 'issues': problems})
        continue
    day, match = raw[mid][0]
    c = canonical[cid]
    dt = None
    clock = str(match.get('kickoff') or '')
    if re.fullmatch(r'\d{1,2}:\d{2}(?::\d{2})?', clock):
        try:
            dt = datetime.fromisoformat(f'{day}T{clock}').replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    delta = abs((dt - c['start_timestamp']).total_seconds()) if dt and c['start_timestamp'] else None
    if delta is None or delta > 900:
        problems.append('KICKOFF_DELTA_GT_15MIN')
    lhs = (score_num((match.get('home') or {}).get('score')),
           score_num((match.get('away') or {}).get('score')))
    rhs = (c['home_score'], c['away_score'])
    if None not in lhs and None not in rhs and lhs != rhs:
        problems.append('SCORE_CONFLICT')
    home_sim = sim((match.get('home') or {}).get('name'), c['home_team__name'])
    away_sim = sim((match.get('away') or {}).get('name'), c['away_team__name'])
    check = {}
    for side in ('home', 'away'):
        x = (match.get(side) or {}).get('id')
        check[side] = independent_state(team_votes, x, mid, c[f'{side}_team_id'])
        if check[side] == 'CONFLICT':
            problems.append(side.upper() + '_TEAM_ID_CONFLICT')
    check['league'] = independent_state(
        league_votes, (match.get('league') or {}).get('id'), mid, c['tournament_id']
    )
    if check['league'] == 'CONFLICT':
        problems.append('LEAGUE_ID_CONFLICT')
    if problems:
        state = 'REVIEW'
    elif all(s.startswith('SUPPORTED_') for s in check.values()):
        state = 'CROSS_SUPPORTED'  # NOT manual verification / NOT safe for import
    else:
        state = 'CONSISTENT_UNPROVEN'
    states[state] += 1
    item = {'external_id': mid, 'canonical_id': cid, 'method': method,
            'status': state, 'time_delta_seconds': delta,
            'name_similarity': [round(home_sim, 3), round(away_sim, 3)],
            'id_evidence': check, 'issues': problems}
    rows.append(item)
    if problems:
        issues.append(item)
report = {'policy': 'read_only_not_production_verified', 'source_dir': str(root),
          'counts': dict(states), 'cross_date_ids_quarantined': len(duplicates),
          'issues': issues, 'links': rows}
report_path = root / 'lfa_p4_independent_checks.json'
report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
print('LFA P4 — CROSS CHECK / NO HTTP / NO DB WRITES')
print('Checked candidates:', len(source_links), '| Distinct IDs:', len(ext_counts))
print('P4 classification:', dict(states))
print('Cross-date IDs quarantined:', len(duplicates))
print('Review issues:', len(issues))
for issue in issues[:12]:
    print('  REVIEW:', issue['external_id'], issue['issues'])
print('P4 report:', report_path)

if os.environ.get('LFA_PROBE') != '1':
    print('P5 network disabled. To probe 30 details: LFA_PROBE=1 python manage.py shell < script')
else:
    import requests
    key = os.getenv('LIVE_FOOTBALL_API_KEY', '').strip()
    if not key:
        env_file = Path('.env')
        if env_file.exists():
            for line in env_file.read_text(encoding='utf-8').splitlines():
                if line.startswith('LIVE_FOOTBALL_API_KEY='):
                    key = line.split('=', 1)[1].strip().strip('"\'')
                    break
    if not key:
        key = getpass.getpass('LFA API key (hidden): ').strip()
    if not key:
        raise SystemExit('Missing API key')

    audit_dir = root / 'p5_details'
    audit_dir.mkdir(parents=True, exist_ok=True)
    audit_dir.chmod(0o700)
    selected = p3.get('stat_probe_candidates') or []
    if len(selected) > 30:
        raise SystemExit('Sample exceeds hard budget of 30')
    # P3 sample is exploratory: nonrandom, max two per league.
    valid = {r['external_id']: r for r in rows if r['status'] != 'REVIEW'}
    summaries = []
    request_count = 0
    balance = None
    core = ('shots', 'shots_on_target', 'corners', 'possession')
    for item in selected:
        mid = str(item['external_id'])
        if mid not in valid or mid in duplicates or not re.fullmatch(r'[A-Za-z0-9_-]{8,128}', mid):
            print('SKIP identity not eligible:', mid)
            continue
        fp = audit_dir / f'{mid}.json'
        if fp.exists():
            obj = json.loads(fp.read_text(encoding='utf-8'))
            cached = True
        else:
            if request_count >= 30 or (balance is not None and balance <= 400):
                print('STOP request budget or remaining-credit reserve')
                break
            try:
                response = requests.get(
                    'https://live-football-api.com/api/v1/live_match_details',
                    params={'api_key': key, 'match_id': mid, 'lang': 'en'},
                    timeout=(5, 30), allow_redirects=False,
                )
                request_count += 1
                if response.status_code != 200:
                    print('STOP HTTP', response.status_code, 'match', mid)
                    break
                obj = response.json()
                if not isinstance(obj, dict) or obj.get('success') is not True:
                    print('STOP unsuccessful API response for', mid)
                    break
                if isinstance(obj.get('credits_remaining'), int):
                    balance = obj['credits_remaining']
                with fp.open('x', encoding='utf-8') as out:
                    os.chmod(fp, 0o600)
                    json.dump({'fetched_at_utc': datetime.now(timezone.utc).isoformat(),
                               'external_id': mid, 'response': obj}, out,
                              ensure_ascii=False)
                cached = False
            except (requests.RequestException, ValueError) as e:
                print('STOP network/JSON:', type(e).__name__, 'match', mid)
                break
            time.sleep(0.6)
        if 'response' in obj:
            obj = obj['response']
        data = obj.get('data') or {}
        if not isinstance(data, dict):
            data = {}
        stats = data.get('stats') or []
        events = data.get('events') or []
        if not isinstance(stats, list):
            stats = []
        if not isinstance(events, list):
            events = []
        pairs = {}
        for st in stats:
            if not isinstance(st, dict):
                continue
            name = str(st.get('type') or '').strip().lower()
            a, b = st.get('home'), st.get('away')
            if a is None or b is None or str(a).strip() in ('', '-') or str(b).strip() in ('', '-'):
                continue
            try:
                ha = float(str(a).replace('%', '').replace(',', '.'))
                aw = float(str(b).replace('%', '').replace(',', '.'))
            except (ValueError, TypeError):
                continue
            if name and ha >= 0 and aw >= 0 and name not in pairs:
                pairs[name] = (ha, aw)
        summary = {
            'external_id': mid, 'canonical_id': int(item['canonical_id']),
            'league_id': item.get('lfa_league_id'),
            'status': valid[mid]['status'], 'cached': cached,
            'pairs': sorted(pairs), 'pair_count': len(pairs),
            'core_count': sum(x in pairs for x in core),
            'core_four': all(x in pairs for x in core),
            'events': len(events), 'stale': data.get('stale'),
            'response_match_id': data.get('match_id'),
        }
        summaries.append(summary)
        print('DETAIL', mid, 'pairs=', len(pairs), 'core=', summary['core_count'],
              'events=', len(events), 'stale=', summary['stale'], 'cached=', cached)
    counts = Counter()
    types = Counter()
    for x in summaries:
        counts['tested'] += 1
        counts['any_pairs'] += int(x['pair_count'] > 0)
        counts['core_2plus'] += int(x['core_count'] >= 2)
        counts['core_four'] += int(x['core_four'])
        counts['events_present'] += int(x['events'] > 0)
        counts['response_id_mismatch'] += int(x['response_match_id'] not in (None, x['external_id']))
        types.update(x['pairs'])
    output = {'policy': 'exploratory_sample_only_no_canonical_writes',
              'requests_this_run': request_count, 'last_known_credits': balance,
              'counts': dict(counts), 'stat_types': dict(types), 'matches': summaries}
    out_path = root / 'lfa_p5_stat_quality.json'
    out_path.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding='utf-8')
    print('\nLFA P5 — QUALITY SUMMARY')
    print('Requests this run:', request_count, '/30; cached:', sum(x['cached'] for x in summaries))
    print('Last known balance:', balance)
    print('Sample:', dict(counts))
    print('Stat types:', dict(types))
    print('Report:', out_path)
    print('NO DB WRITES / NO CANONICAL MODIFICATIONS')
