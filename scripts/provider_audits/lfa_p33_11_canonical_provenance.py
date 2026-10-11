#!/usr/bin/env python3
"""LFA P33.11: bounded provenance of P33.10 *candidate* canonical matches.

No LFA HTTP. Production PostgreSQL SELECT only via sudo -u postgres psql,
explicit READ ONLY and bounded results. No provider mappings are created.
Reads frozen P33.10 and saves a NEW immutable forensic summary.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timezone
from hashlib import sha256
import json
import re

from lfa_p33_10_production_readonly_crossmatch import psql_json_rows
from lfa_p33_6_crossprovider_forensic import load_frozen_sources

MAX_CANONICAL_IDS = 100
MAX_PROVIDER_ROWS = 1000


def validate_id(value):
    if type(value) is not int or value <= 0:
        raise ValueError(f'Unsafe canonical ID: {value!r}')
    return value


def minute_offsets(kickoff, clock, days):
    actual = datetime.fromisoformat(kickoff.replace('Z', '+00:00'))
    if actual.tzinfo is None or not re.fullmatch(r'\d{2}:\d{2}', clock):
        raise ValueError('Invalid timestamp/clock')
    actual = actual.astimezone(timezone.utc)
    result = {}
    for day in days:
        reference = datetime.fromisoformat(f'{day}T{clock}:00+00:00')
        result[day] = round((actual - reference).total_seconds() / 60, 1)
    return result


def candidate_entries(doc, targets, shared, prospective, p32_id):
    entries = []
    for mid in shared:
        d = doc['overlap_evidence'][mid]
        entries.append((mid, 'OVERLAP', d['classification'], d['candidates']))
    for item in prospective:
        mid = item['lfa_id']
        entries.append((mid, 'PROSPECTIVE_ARCHIVE', 'CANDIDATE_ONLY', doc['prospective_evidence'][mid]))
    entries.append((p32_id, 'P32_ONE_MATCH', 'CANDIDATE_ONLY', doc['p32_evidence']))
    ids = set()
    result = []
    for mid, kind, classification, candidates in entries:
        target = targets[mid]
        observed = []
        for c in candidates:
            cid = validate_id(c['canonical_match_id'])
            ids.add(cid)
            observed.append({
                **c,
                'minutes_offset_per_calendar_day': minute_offsets(
                    c['canonical_kickoff_utc'], target['clock'], target['dates']),
                'identity_status': 'UNVERIFIED_TEXT_AND_CLOCK_CANDIDATE',
            })
        result.append({
            'lfa_id': mid, 'kind': kind, 'classification': classification,
            'lfa_home': target['home'], 'lfa_away': target['away'],
            'lfa_league': target['league'], 'lfa_clock': target['clock'],
            'lfa_calendar_days': target['dates'], 'candidates': observed,
        })
    if len(ids) > MAX_CANONICAL_IDS:
        raise RuntimeError('Candidate canonical-ID cap exceeded')
    return result, sorted(ids)


def provider_rows(ids):
    if not ids:
        return [], []
    vals = ','.join(str(validate_id(x)) for x in ids)
    external_sql = f"""
SELECT json_build_object(
 'kind', 'external_id', 'match_id', e.match_id,
 'provider', e.provider::text, 'external_id', e.external_id::text
)::text
FROM public.football_externalmatchid e
WHERE e.match_id IN ({vals})
ORDER BY e.match_id, e.provider, e.external_id
LIMIT {MAX_PROVIDER_ROWS+1};"""
    link_sql = f"""
SELECT json_build_object(
 'kind', 'provider_link', 'match_id', p.match_id,
 'provider_id', p.provider_id::text,
 'external_match_id', p.external_match_id::text,
 'source_kickoff', p.source_kickoff,
 'kickoff_delta_seconds', p.kickoff_delta_seconds
)::text
FROM public.provider_data_providermatchlink p
WHERE p.match_id IN ({vals})
ORDER BY p.match_id, p.provider_id, p.external_match_id
LIMIT {MAX_PROVIDER_ROWS+1};"""
    ex = psql_json_rows(external_sql)
    lk = psql_json_rows(link_sql)
    if len(ex) > MAX_PROVIDER_ROWS or len(lk) > MAX_PROVIDER_ROWS:
        raise RuntimeError('Bounded provider row cap exceeded; no output written')
    return ex, lk


def attach_provenance(entries, external_rows, link_rows):
    ex_by_id = defaultdict(list)
    link_by_id = defaultdict(list)
    for row in external_rows:
        ex_by_id[validate_id(row['match_id'])].append(row)
    for row in link_rows:
        link_by_id[validate_id(row['match_id'])].append(row)
    for entry in entries:
        for c in entry['candidates']:
            cid = c['canonical_match_id']
            ex = ex_by_id[cid]
            lk = link_by_id[cid]
            c['canonical_external_id_providers'] = dict(Counter(
                x['provider'] for x in ex))
            c['canonical_link_provider_ids'] = dict(Counter(
                x['provider_id'] for x in lk))
            c['canonical_external_id_count'] = len(ex)
            c['canonical_link_count'] = len(lk)
            c['canonical_link_kickoff_values'] = sorted({
                str(x['source_kickoff']) for x in lk
                if x.get('source_kickoff') is not None
            })[:12]
            c['important_limit'] = (
                'Existing provider links corroborate the canonical fixture only; '
                'they DO NOT establish an LFA-to-canonical mapping.')
    return entries


def main():
    import lfa_p32_prematch_prospective_probe as p32
    import lfa_p33_offline_preflight as p33
    p32.frozen_source_check()
    p33.verify_p32(p32, p32.p30)
    inv_path, targets, shared, prospective = load_frozen_sources(p32, p33)
    source_path = p32.RUN.parent / 'p33_crossprovider_forensic_v1' / 'p33_10_production_readonly_report_v1.json'
    source_bytes = source_path.read_bytes()
    doc = json.loads(source_bytes)
    if (doc.get('protocol') != 'LFA_P33_10_PRODUCTION_READ_ONLY_CROSSMATCH'
            or doc.get('production_database') != 'football_predictor'
            or doc.get('overlap_lfa_ids') != 34
            or doc.get('prospective_lfa_ids') != 10
            or doc.get('unique_targets') != 45
            or doc.get('canonical_rows_scanned', 0) <= 0
            or doc.get('frozen_p33_inventory_sha256') != sha256(inv_path.read_bytes()).hexdigest()):
        raise RuntimeError('P33.10 source integrity/identity mismatch')
    entries, ids = candidate_entries(doc, targets, shared, prospective, p32.TARGET['lfa_id'])
    ex, links = provider_rows(ids)
    attach_provenance(entries, ex, links)
    counts = Counter(x['classification'] for x in entries if x['kind'] == 'OVERLAP')
    result = {
        'protocol': 'LFA_P33_11_CANONICAL_PROVENANCE_READ_ONLY',
        'generated_at_utc': datetime.now(timezone.utc).isoformat(),
        'p33_10_sha256': sha256(source_bytes).hexdigest(),
        'p33_inventory_sha256': sha256(inv_path.read_bytes()).hexdigest(),
        'canonical_ids_examined': len(ids),
        'canonical_external_id_rows': len(ex), 'canonical_provider_link_rows': len(links),
        'overlap_counts': dict(counts),
        'rows': entries,
        'interpretation': 'Text/clock match is NOT a confirmed LFA identity. Canonical provider provenance is not LFA provenance.',
        'restrictions': ['HTTP 0', 'PRODUCTION PostgreSQL READ ONLY', 'DB WRITES 0',
                         'RAW UNCHANGED', 'NO_MAPPING_PROMOTION', 'MODEL 0', 'PRODUCT 0'],
    }
    dest = source_path.parent / 'p33_11_canonical_provenance_v1.json'
    if dest.exists():
        raise RuntimeError('Immutable P33.11 report already exists; refusing overwrite: ' + str(dest))
    p32.p30.write_once(dest, result)
    print('===== LFA P33.11 / CANONICAL PROVENANCE =====')
    print('Source SHA:', result['p33_10_sha256'])
    print('Overlaps:', dict(counts))
    print('Candidate canonical IDs:', len(ids), 'external IDs:', len(ex), 'provider links:', len(links))
    print('\n9 overlap cases with a SINGLE text/clock candidate:')
    for row in entries:
        if not row['classification'].startswith('SINGLE_TEXT_CLOCK_CANDIDATE'):
            continue
        c = row['candidates'][0]
        print(row['lfa_id'], row['lfa_home'], '-', row['lfa_away'],
              '=>', c['canonical_match_id'], c['canonical_kickoff_utc'],
              'offset_minutes', c['minutes_offset_per_calendar_day'],
              'similarity', (c['home_similarity'], c['away_similarity']),
              'providers', c['canonical_external_id_providers'],
              'link_ids', c['canonical_link_provider_ids'])
    print('\nProspective frozen archived-calendar cohort (NOT authorized for HTTP):')
    for row in entries:
        if row['kind'] != 'PROSPECTIVE_ARCHIVE':
            continue
        print(row['lfa_home'], '-', row['lfa_away'], '=>', [
            {'canonical_id': c['canonical_match_id'],
             'offset_minutes': c['minutes_offset_per_calendar_day'],
             'external_providers': c['canonical_external_id_providers'],
             'link_provider_ids': c['canonical_link_provider_ids']}
            for c in row['candidates']])
    p32_entry = next(x for x in entries if x['kind'] == 'P32_ONE_MATCH')
    print('\nP32:', [(x['canonical_match_id'], x['minutes_offset_per_calendar_day'],
                     x['canonical_external_id_providers'], x['canonical_link_provider_ids'])
                    for x in p32_entry['candidates']])
    print('IMMUTABLE REPORT:', dest)
    print('HTTP 0 / PRODUCTION READ ONLY / NO MAPPING / NO PRODUCT USE')


if __name__ == '__main__':
    main()
