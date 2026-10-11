from __future__ import annotations
import json
import re
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from pathlib import Path
from football.models import Match

ROOTS = sorted(Path('artifacts/provider_audits').glob('lfa_p0_*'), reverse=True)
if not ROOTS:
    raise SystemExit('LFA P0 snapshots missing')
ROOT = ROOTS[0]
FILES = sorted(ROOT.glob('[0-9][0-9]_matches.json'))
if len(FILES) != 3:
    raise SystemExit(f'Expected 3 dated /matches receipts; found {[x.name for x in FILES]}')

rows = defaultdict(list)
for path in FILES:
    data = json.loads(path.read_text(encoding='utf-8')).get('data') or {}
    assert data.get('timezone') == 'UTC', (path, data.get('timezone'))
    day = str(data.get('date'))
    datetime.fromisoformat(day)
    for m in data.get('matches') or []:
        if not isinstance(m, dict) or not m.get('id'):
            continue
        item = dict(m)
        item['_source_day'] = day
        rows[str(item['id'])].append(item)

ids_with_duplicates = {k: v for k,v in rows.items() if len(v)>1}
unique = {k: v[0] for k, v in rows.items() if len(v)==1}

def norm(v):
    v = unicodedata.normalize('NFKD', str(v or ''))
    v = ''.join(c for c in v if not unicodedata.combining(c))
    return ' '.join(re.findall(r'[a-z0-9]+', v.lower()))

def sim(a,b):
    return SequenceMatcher(None, norm(a), norm(b)).ratio()

def score(v):
    try:
        return int(v) if v is not None and str(v).strip() != '' else None
    except (TypeError, ValueError):
        return None

def is_final(m):
    status = m.get('status') or {}
    if not isinstance(status,dict):
        return False
    return str(status.get('state','')).lower() == 'postgame' or str(status.get('status','')).lower() in ('finished','ft','ended')

def kickoff(m):
    val = m.get('kickoff')
    if not val or not re.fullmatch(r'\d{1,2}:\d{2}(?::\d{2})?', str(val)):
        return None
    try:
        return datetime.fromisoformat(f"{m['_source_day']}T{val}").replace(tzinfo=timezone.utc)
    except ValueError:
        return None

valid = {i: (m, kickoff(m)) for i,m in unique.items()}
valid = {i:(m,t) for i,(m,t) in valid.items() if t is not None}
print('LFA P2 / READ ONLY / NO HTTP / NO DB WRITES')
print('RAW rows:',sum(map(len,rows.values())), 'unique external IDs:',len(rows), 'duplicate IDs:',len(ids_with_duplicates))
for key, copies in list(ids_with_duplicates.items())[:20]:
    print(' CROSS-DATE',key,[(x['_source_day'],x.get('kickoff'),(x.get('home') or {}).get('name'),(x.get('away') or {}).get('name')) for x in copies])

canonical={}
for day in sorted({m['_source_day'] for m in unique.values()}):
    start=datetime.fromisoformat(day).replace(tzinfo=timezone.utc)
    queryset = Match.objects.filter(start_timestamp__gte=start-timedelta(days=1),start_timestamp__lt=start+timedelta(days=2)).values('id','start_timestamp','home_team_id','away_team_id','home_team__name','away_team__name','tournament_id','tournament__name','home_score','away_score')
    for c in queryset.iterator(chunk_size=2000):
        canonical[c['id']] = c
buckets=defaultdict(list)
for c in canonical.values():
    buckets[int(c['start_timestamp'].timestamp()//300)].append(c)

def candidates(t):
    index=int(t.timestamp()//300)
    result=[]
    for k in range(index-3,index+4):
        for c in buckets.get(k,()):
            delta=abs((c['start_timestamp']-t).total_seconds())
            if delta<=900:
                result.append((c,delta))
    return result

def conflict(m,c):
    if not is_final(m):
        return False
    sh=score((m.get('home') or {}).get('score'))
    sa=score((m.get('away') or {}).get('score'))
    if None in (sh,sa,c['home_score'],c['away_score']):
        return False
    return (sh,sa)!=(c['home_score'],c['away_score'])

# Round 1: name+time anchors. No self-trained aliases yet.
anchors={}
issues=[]
for i,(m,t) in valid.items():
    matches=[]
    for c,delta in candidates(t):
        h=sim((m.get('home') or {}).get('name'),c['home_team__name'])
        a=sim((m.get('away') or {}).get('name'),c['away_team__name'])
        value=.46*(h+a)+.08*(1-delta/900)
        matches.append((value,c,delta,h,a))
    matches.sort(key=lambda x:x[0],reverse=True)
    if not matches:
        continue
    best=matches[0]
    margin=best[0]-(matches[1][0] if len(matches)>1 else -1)
    value,c,delta,h,a=best
    if h>=.88 and a>=.88 and delta<=900 and margin>=.08:
        if conflict(m,c):
            issues.append({'external_id':i,'kind':'SCORE_CONFLICT','canonical_id':c['id'],'league':(m.get('league') or {}).get('name'),'lfa_teams':[(m.get('home') or {}).get('name'),(m.get('away') or {}).get('name')],'canonical_teams':[c['home_team__name'],c['away_team__name']],'lfa_score':[(m.get('home') or {}).get('score'),(m.get('away') or {}).get('score')],'canonical_score':[c['home_score'],c['away_score']],'kickoff_diff_sec':delta})
        else:
            anchors[i] = (c,value)

# Reverse uniqueness: one canonical match cannot have multiple LFA IDs.
counts=Counter(c['id'] for c,_ in anchors.values())
anchors={i:pair for i,pair in anchors.items() if counts[pair[0]['id']]==1}

# Reusable provider team identities, from independently strong match anchors.
team_votes=defaultdict(Counter)
league_votes=defaultdict(Counter)
for i,(c,value) in anchors.items():
    m=valid[i][0]
    for side in ('home','away'):
        sid=(m.get(side) or {}).get('id')
        cid=c[f'{side}_team_id']
        if sid is not None and cid is not None:
            team_votes[str(sid)][cid]+=1
    lid=(m.get('league') or {}).get('id')
    if lid is not None:
        league_votes[str(lid)][c['tournament_id']]+=1

def stable_map(votes,min_evidence=2):
    chosen={}
    for external,v in votes.items():
        main,n=v.most_common(1)[0]
        if n >= min_evidence and n/sum(v.values()) >= .9:
            chosen[external]=main
    # inverse conflict: two external IDs to same canonical ID should be reviewed
    reverse=Counter(chosen.values())
    return {ext:cid for ext,cid in chosen.items() if reverse[cid]==1}

team_map=stable_map(team_votes)
league_map=stable_map(league_votes)

# Round 2: exactly-mapped teams; league consistency if league mapping exists.
graph={}
for i,(m,t) in valid.items():
    if i in anchors:
        continue
    home=(m.get('home') or {})
    away=(m.get('away') or {})
    hid=team_map.get(str(home.get('id')))
    aid=team_map.get(str(away.get('id')))
    if hid is None or aid is None:
        continue
    lid=str((m.get('league') or {}).get('id'))
    cs=[(c,delta) for c,delta in candidates(t)
        if c['home_team_id']==hid and c['away_team_id']==aid
        and (lid not in league_map or c['tournament_id']==league_map[lid])]
    if len(cs)==1:
        c,delta=cs[0]
        if conflict(m,c):
            issues.append({'external_id':i,'kind':'SCORE_CONFLICT_GRAPH','canonical_id':c['id'],'lfa_score':[home.get('score'),away.get('score')],'canonical_score':[c['home_score'],c['away_score']]})
        else:
            graph[i]=(c,1-delta/900)

# One-to-one across both rounds, not just within each stage.
merged={**anchors,**graph}
all_counts=Counter(c['id'] for c,_ in merged.values())
accepted={i:pair for i,pair in merged.items() if all_counts[pair[0]['id']]==1}
status=Counter()
links=[]
for i,(m,t) in valid.items():
    if i in accepted:
        c,value=accepted[i]
        method='NAME_TIME_ANCHOR' if i in anchors else 'TEAM_GRAPH'
        status[method]+=1
        links.append({'external_id':i,'canonical_id':c['id'],'method':method,'lfa_team_ids':[(m.get('home') or {}).get('id'),(m.get('away') or {}).get('id')],'canonical_team_ids':[c['home_team_id'],c['away_team_id']],'lfa_league_id':(m.get('league') or {}).get('id'),'canonical_tournament_id':c['tournament_id'],'kickoff_utc':t.isoformat(),'score_conflict':False})
    else:
        if not candidates(t):
            status['NO_TIME_CANDIDATE']+=1
        elif i in merged:
            status['CANONICAL_COLLISION_REVIEW']+=1
        else:
            status['NEEDS_IDENTITY_REVIEW']+=1
status['CROSS_DATE_DUPLICATE_REVIEW']=len(ids_with_duplicates)
status['MISSING_KICKOFF']=len(unique)-len(valid)

report={'source':str(ROOT),'raw_rows':sum(map(len,rows.values())),'unique_external_ids':len(rows),'status_counts':dict(status),'team_mappings_auto':len(team_map),'league_mappings_auto':len(league_map),'cross_date_duplicates':{i:[{'calendar_date':x['_source_day'],'kickoff':x.get('kickoff'),'status':x.get('status')} for x in vs] for i,vs in ids_with_duplicates.items()},'conflicts':issues,'link_candidates':links,'policy':'read_only_candidate_not_verified'}
output=ROOT/'lfa_p2_identity_audit.json'
output.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
print('\nAUTO TEAM ID MAP:',len(team_map),'AUTO LEAGUE ID MAP:',len(league_map))
for k,v in status.most_common():
    print(f' {k:30} {v:5}')
print('SCORING CONFLICTS:',len(issues))
for issue in issues[:15]:
    print(' REVIEW:', issue)
print('P2 candidates:',len(links),'/',len(rows),'unique match IDs')
print('REPORT:',output)
print('READ ONLY / NO HTTP / NO DB WRITES')
