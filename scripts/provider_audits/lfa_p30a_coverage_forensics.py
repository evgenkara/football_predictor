#!/usr/bin/env python3
"""LFA P30A: no-HTTP, no-DB, no-write diagnostics of frozen P30 receipts.

Run from /data/projects/football_predictor:
    python -B scripts/provider_audits/lfa_p30a_coverage_forensics.py
"""
from __future__ import annotations

import collections
import hashlib
import json
import math
import re
from pathlib import Path

ROOT = Path('artifacts/provider_audits/lfa_p0_20261010T112604/p30_one_paid_decision_v1')
EXPECTED_PLAN = 'f232480995ad0d7c64fcf2a33f6b5d4a0ea261dfd57c4f845fca79ebba4f675f'
EXPECTED_START_BALANCE = 418
LABELS = {
    'total_shots': 'shots',
    'shots_on_target': 'shots_on_target',
    'corners': 'corners',
    'possession': 'possession',
    'expected_goals_xg': 'xg',
    'expected_goals': 'xg',
    'xg': 'xg',
}
CORE = ('shots', 'shots_on_target', 'corners', 'possession')


def checksum(value):
    raw = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    return hashlib.sha256(raw).hexdigest()


def read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def number(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        n = float(str(value).strip().rstrip('%'))
        return n if math.isfinite(n) and n >= 0 else None
    except (TypeError, ValueError, OverflowError):
        return None


def normalize_label(s):
    return re.sub('[^a-z0-9]+', '_', str(s or '').lower()).strip('_')


def extract_fields(data):
    stats = data.get('stats') or []
    if not isinstance(stats, list):
        return {}, ['INVALID_STATS_CONTAINER']
    fields, issues = {}, []
    for row in stats:
        if not isinstance(row, dict):
            issues.append('INVALID_ROW')
            continue
        raw_label = row.get('label') or row.get('type') or ''
        field = LABELS.get(normalize_label(raw_label))
        if not field:
            continue
        home, away = number(row.get('home')), number(row.get('away'))
        if home is None or away is None:
            issues.append('INVALID_' + field.upper())
            continue
        if field in fields and fields[field] != (home, away):
            issues.append('DUPLICATE_CONFLICT_' + field.upper())
            continue
        fields[field] = (home, away)
    if not stats:
        issues.append('NO_STAT_ROWS')
    if 'possession' in fields:
        h, a = fields['possession']
        if abs(h+a-100)>1:
            issues.append('POSSESSION_NOT_100')
    if 'shots' in fields and 'shots_on_target' in fields:
        if any(shot_on > shot for shot_on, shot in zip(fields['shots_on_target'], fields['shots'])):
            issues.append('SHOTS_ON_TARGET_OVER_TOTAL')
    return fields, sorted(set(issues))


def audit(manifest, receipts, attempts):
    if manifest.get('plan_sha256') != EXPECTED_PLAN or checksum(manifest.get('targets')) != EXPECTED_PLAN:
        raise ValueError('frozen P30 manifest hash mismatch')
    targets = manifest['targets']
    seen, by_stratum, missing_core, rows = 0, collections.defaultdict(collections.Counter), collections.Counter(), []
    by_league = collections.defaultdict(collections.Counter)
    credit_anomalies = []
    for t in targets:
        key = (t['kind'], str(t['key']))
        marker_present = key in attempts
        rec = receipts.get(key)
        if rec is None:
            if marker_present:
                raise ValueError('orphan attempt marker ' + str(key))
            continue
        if not marker_present:
            raise ValueError('receipt without attempt marker ' + str(key))
        if rec.get('target') != t or rec.get('plan_sha256') != EXPECTED_PLAN or rec.get('payload_sha256') != checksum(rec.get('payload')):
            raise ValueError('tampered receipt ' + str(key))
        seen += 1
        if rec.get('credits_remaining') != EXPECTED_START_BALANCE - seen:
            credit_anomalies.append((key,rec.get('credits_remaining'),EXPECTED_START_BALANCE-seen))
        if rec.get('status') != 200 or not isinstance(rec.get('payload'), dict) or rec['payload'].get('success') is not True:
            raise ValueError('unsuccessful response ' + str(key))
        if t['kind'] == 'history':
            continue
        d=rec['payload'].get('data') or {}
        if not isinstance(d, dict) or str(d.get('match_id')) != str(t['id']):
            raise ValueError('LFA match identity mismatch ' + str(key))
        head=d.get('header') or {}
        if (str((head.get('home') or {}).get('id')) != t['home_id'] or
            str((head.get('away') or {}).get('id')) != t['away_id']):
            raise ValueError('LFA team identity mismatch ' + str(key))
        fields, issues=extract_fields(d)
        core=all(f in fields for f in CORE)
        xg=fields.get('xg')
        xg_usable=xg is not None and xg != (0,0)
        xg_zero=xg==(0,0)
        missing=[f for f in CORE if f not in fields]
        grp=t.get('stratum','UNKNOWN'); lc=str(t.get('league_name') or t.get('league_id'))
        group=by_stratum[grp]; league=by_league[lc]
        for counter in (group,league):
            counter['n']+=1
            counter['core']+=int(core)
            counter['xg']+=int(xg_usable)
            counter['xg_zero']+=int(xg_zero)
            counter['no_stat_rows']+=int('NO_STAT_ROWS' in issues)
            counter['issues']+=int(bool(issues))
        for f in missing: missing_core[f]+=1
        rows.append(dict(id=t['id'],stratum=grp,league=lc,core=core,xg=xg_usable,xg_zero=xg_zero,
                         missing_core=missing,issues=issues,labels=sorted(fields)))
    if credit_anomalies:
        raise ValueError('credit continuity failure: '+repr(credit_anomalies[:2]))
    return {'seen_receipts':seen,'by_stratum':dict(by_stratum),'by_league':dict(by_league),
            'missing_core_fields':dict(missing_core),'rows':rows}


def main():
    manifest_file=ROOT/'manifest.json'
    if not manifest_file.is_file():
        raise SystemExit('STOP: run from Magicscore project root; missing P30 manifest')
    manifest=read_json(manifest_file)
    receipts={};attempts=set()
    for t in manifest.get('targets') or []:
        k=(t['kind'],str(t['key']))
        fp=ROOT/'receipts'/f'{k[0]}_{k[1]}.json'
        mk=ROOT/'attempts'/f'{k[0]}_{k[1]}.json'
        if mk.exists(): attempts.add(k)
        if fp.exists(): receipts[k]=read_json(fp)
    result=audit(manifest,receipts,attempts)
    print('LFA P30A — COVERAGE FORENSICS / READ ONLY / NO HTTP / NO DB')
    print('FROZEN_PLAN',EXPECTED_PLAN)
    print('RECEIPTS',result['seen_receipts'],'DETAILS',len(result['rows']))
    for grp,stat in sorted(result['by_stratum'].items()):
        print('STRATUM',grp,dict(stat))
    print('MISSING_CORE_FIELDS',result['missing_core_fields'])
    print('CORE_MISSING_MATCHES')
    for r in result['rows']:
        if not r['core'] or r['issues'] or r['xg_zero']:
            print(' ',r['id'],r['league'],'core',r['core'],'xg',r['xg'],'missing',r['missing_core'],'issues',r['issues'])
    print('LEAGUES_WITH_2PLUS')
    for league,c in sorted(result['by_league'].items(),key=lambda kv:(-kv[1]['n'],kv[0])):
        if c['n']>=2: print(' ',league,dict(c))
    print('OBSERVATION: population = mature finished matches from frozen LFA October calendar; not all Magicscore fixtures')
    print('HTTP 0 / DB 0 / FILE WRITES 0 / SAFE 0 / PRODUCT 0')


if __name__=='__main__': main()
