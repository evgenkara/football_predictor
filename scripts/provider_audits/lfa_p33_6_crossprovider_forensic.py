#!/usr/bin/env python3
"""P33.6: immutable LFA calendar vs local canonical DB forensic.

No outbound HTTP. PostgreSQL transactions are strictly READ ONLY. No mappings
are written or promoted. Historical P0/P32 are validated, never modified.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from hashlib import sha256
from pathlib import Path
import json
import os
import re
import unicodedata

MAX_MATCH_ROWS = 12000
MAX_MAPPING_ROWS = 200
MAX_SHOW = 18
ALIGNED_WINDOW_MIN = 120


def norm_name(value):
    text = unicodedata.normalize('NFKD', str(value or '').casefold())
    text = ''.join(c for c in text if not unicodedata.combining(c))
    text = re.sub(r'[^a-z0-9]+', ' ', text)
    return ' '.join(text.split())


def similarity(a, b):
    a, b = norm_name(a), norm_name(b)
    if not a or not b:
        return 0.0
    if min(len(a), len(b)) / max(len(a), len(b)) < 0.55:
        return 0.0
    return SequenceMatcher(None, a, b).ratio()


def as_utc(value):
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return None
        return value.astimezone(timezone.utc)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        seconds = float(value)
        if abs(seconds) > 1e11:
            seconds /= 1000
        try:
            return datetime.fromtimestamp(seconds, tz=timezone.utc)
        except (OverflowError, ValueError, OSError):
            return None
    return None


def day_alignment(clock, day_a, day_b, canon):
    """Return date supported by clock ONLY, not a confirmed identity mapping."""
    if canon is None or not re.fullmatch(r'\d{2}:\d{2}', clock or ''):
        return 'NO_TEMPORAL_EVIDENCE'
    vals = []
    for day in (day_a, day_b):
        try:
            expected = datetime.fromisoformat(day + 'T' + clock + ':00+00:00')
        except ValueError:
            return 'NO_TEMPORAL_EVIDENCE'
        vals.append((day, abs((canon - expected).total_seconds()) / 60))
    closest = sorted(vals, key=lambda x: x[1])
    if closest[0][1] <= ALIGNED_WINDOW_MIN and closest[1][1] > ALIGNED_WINDOW_MIN:
        return 'CLOCK_ALIGNS_' + closest[0][0]
    if closest[0][1] <= ALIGNED_WINDOW_MIN:
        return 'AMBIGUOUS_CLOCK'
    return 'NEITHER_DAY_ALIGNED'


def model_fk_to(model, related_model):
    fields = [f for f in model._meta.concrete_fields
              if getattr(f, 'is_relation', False)
              and getattr(f, 'related_model', None) == related_model]
    return [f.attname for f in fields]


def name_field(model):
    names = {f.name for f in model._meta.concrete_fields}
    return next((n for n in ('name', 'display_name', 'short_name', 'title') if n in names), None)


def load_frozen_sources(p32, p33):
    root = p32.p30.ROOT
    report_path = p32.RUN.parent / 'p33_offline_preflight_v1' / 'p33_offline_inventory_v1.json'
    report = json.loads(report_path.read_text())
    manifest = {x['filename']: x['sha256'] for x in report['p0_inventory']['source_snapshots']}
    # Verify ALL P33 archived P0 sources, including historical source 03.
    for name, expected_sha in manifest.items():
        fp = root / name
        if not fp.is_file() or sha256(fp.read_bytes()).hexdigest() != expected_sha:
            raise RuntimeError('Frozen P0 source SHA mismatch: ' + name)
    docs = {}
    for name in ('01_matches.json', '02_matches.json'):
        fp = root / name
        if sha256(fp.read_bytes()).hexdigest() != manifest[name]:
            raise RuntimeError('Frozen calendar SHA mismatch: ' + name)
        data = json.loads(fp.read_text()).get('data')
        if not isinstance(data, dict) or data.get('timezone') != 'UTC':
            raise RuntimeError('Frozen calendar timezone invalid: ' + name)
        docs[data['date']] = {str(x['id']): x for x in data['matches']
                              if isinstance(x, dict) and x.get('id')}
    if set(docs) != {'2026-10-09', '2026-10-10'}:
        raise RuntimeError('Unexpected source calendar days')
    shared = sorted(set(docs['2026-10-09']) & set(docs['2026-10-10']))
    if len(shared) != 34:
        raise RuntimeError(f'P33.4 shared IDs unexpectedly changed: {len(shared)}')
    for mid in shared:
        a, b = docs['2026-10-09'][mid], docs['2026-10-10'][mid]
        if a.get('kickoff') != b.get('kickoff'):
            raise RuntimeError('Shared fixture clock changed: ' + mid)
        for section in ('home', 'away', 'league'):
            if str((a.get(section) or {}).get('id')) != str((b.get(section) or {}).get('id')):
                raise RuntimeError('Shared fixture identity changed: ' + mid)
    original = (p33.MAX_PER_DAY, p33.MAX_PER_COUNTRY, p33.MAX_PER_LEAGUE)
    try:
        p33.MAX_PER_DAY = 24
        p33.MAX_PER_COUNTRY = 24
        p33.MAX_PER_LEAGUE = 24
        baseline = datetime.fromisoformat(report['created_at_utc'])
        inventory = p33.calendar_inventory(root, p32.p30.parse_time, p32.p30.finished, baseline)
        candidates = inventory['provisional_candidates']
    finally:
        p33.MAX_PER_DAY, p33.MAX_PER_COUNTRY, p33.MAX_PER_LEAGUE = original
    if len(candidates) != 10:
        raise RuntimeError('P33.3 candidate population drift: ' + str(len(candidates)))
    targets = {}
    for mid in shared:
        m = docs['2026-10-10'][mid]
        targets[mid] = {
            'kind': 'CALENDAR_OVERLAP', 'lfa_id': mid, 'clock': m['kickoff'],
            'home': p33.label(m.get('home')), 'away': p33.label(m.get('away')),
            'league': p33.label(m.get('league')),
            'dates': ['2026-10-09', '2026-10-10'],
        }
    for x in candidates:
        targets[x['lfa_id']] = {
            'kind': 'PROSPECTIVE_UNVERIFIED', 'lfa_id': x['lfa_id'],
            'clock': x['kickoff_utc'][11:16], 'home': x['home'], 'away': x['away'],
            'league': x['league'], 'dates': [x['kickoff_utc'][:10]],
        }
    mid = p32.TARGET['lfa_id']
    targets[mid] = {
        'kind': 'P32_ONE_MATCH', 'lfa_id': mid, 'clock': '20:00',
        'home': 'Maringá', 'away': 'Floresta',
        'league': 'P32 FROZEN', 'dates': ['2026-10-10'],
    }
    return report_path, targets, shared, candidates


def map_rows(Model, id_field, match_model, ids):
    columns = {f.name for f in Model._meta.concrete_fields}
    if id_field not in columns:
        raise RuntimeError(Model.__name__ + ': required field absent: ' + id_field)
    fks = model_fk_to(Model, match_model)
    keys = [x for x in ('provider', id_field, 'source_kickoff', 'kickoff_delta_seconds')
            if x in columns]
    keys += fks
    rows = list(Model.objects.filter(**{id_field + '__in': list(ids)})
                .order_by('pk').values(*keys)[:MAX_MAPPING_ROWS + 1])
    if len(rows) > MAX_MAPPING_ROWS:
        raise RuntimeError(Model.__name__ + ': direct-ID hit cap exceeded')
    return fks, rows


def bounded_canonical_scan(Match, Team, Tournament, models):
    start = datetime(2026, 10, 8, tzinfo=timezone.utc)
    end = datetime(2026, 10, 12, tzinfo=timezone.utc)
    field = Match._meta.get_field('start_timestamp')
    hname = name_field(Team)
    tname = name_field(Tournament)
    if not hname:
        raise RuntimeError('Team has no recognized name field; no name matching permitted')
    cols = ['pk', 'start_timestamp', 'home_team__' + hname, 'away_team__' + hname]
    if tname:
        cols.append('tournament__' + tname)
    if isinstance(field, models.DateTimeField):
        qs = Match.objects.filter(start_timestamp__gte=start,
                                  start_timestamp__lt=end)
    elif isinstance(field, models.IntegerField):
        sample = Match.objects.exclude(start_timestamp__isnull=True).order_by('-pk').values_list('start_timestamp', flat=True).first()
        if sample is None:
            return [], 'INTEGER_EMPTY'
        scale = 1000 if abs(int(sample)) > 1e11 else 1
        qs = Match.objects.filter(start_timestamp__gte=int(start.timestamp() * scale),
                                  start_timestamp__lt=int(end.timestamp() * scale))
    else:
        return [], 'UNSUPPORTED_TIMESTAMP_' + field.get_internal_type()
    rows = list(qs.order_by('pk').values(*cols)[:MAX_MATCH_ROWS + 1])
    if len(rows) > MAX_MATCH_ROWS:
        return [], 'CAPPED_GT_' + str(MAX_MATCH_ROWS)
    result = []
    for row in rows:
        d = as_utc(row['start_timestamp'])
        if d is not None:
            result.append({'match_id': row['pk'], 'kickoff_utc': d.isoformat(),
                           'date_dt': d,
                           'home': row['home_team__' + hname] or '',
                           'away': row['away_team__' + hname] or '',
                           'league': row.get('tournament__' + tname, '') if tname else ''})
    return result, 'FULL_BOUNDED_SCAN'


def find_candidates(targets, canon):
    results = {}
    for mid, target in targets.items():
        candidates = []
        clocks = []
        for day in target['dates']:
            try:
                clocks.append(datetime.fromisoformat(
                    day + 'T' + target['clock'] + ':00+00:00'))
            except ValueError:
                pass
        for row in canon:
            # This is not a global team identity search: bound to the frozen
            # match's two plausible calendar days plus a one-day safety margin.
            if clocks and min(abs((row['date_dt'] - c).total_seconds())
                              for c in clocks) > 36 * 3600:
                continue
            sh = similarity(target['home'], row['home'])
            if sh < 0.77:
                continue
            sa = similarity(target['away'], row['away'])
            if sa < 0.77 or (sh + sa) / 2 < 0.84:
                continue
            alignment = 'NOT_CHECKED'
            if len(target['dates']) == 2:
                alignment = day_alignment(target['clock'], *target['dates'], row['date_dt'])
            else:
                x = datetime.fromisoformat(target['dates'][0] + 'T' + target['clock'] + ':00+00:00')
                delta = round((row['date_dt'] - x).total_seconds() / 60, 1)
                alignment = ('CLOCK_ALIGNED' if abs(delta) <= ALIGNED_WINDOW_MIN
                             else 'CLOCK_NOT_ALIGNED')
            candidates.append({'canonical_match_id': row['match_id'],
                               'canonical_kickoff_utc': row['kickoff_utc'],
                               'canonical_home': row['home'], 'canonical_away': row['away'],
                               'canonical_league': row['league'],
                               'home_similarity': round(sh, 3),
                               'away_similarity': round(sa, 3),
                               'temporal_alignment': alignment})
        candidates.sort(key=lambda x: (-(x['home_similarity'] + x['away_similarity']),
                                       x['canonical_match_id']))
        results[mid] = candidates[:3]
    return results


def main():
    import lfa_p32_prematch_prospective_probe as p32
    import lfa_p33_offline_preflight as p33

    p32.frozen_source_check()
    p33.verify_p32(p32, p32.p30)
    report_path, targets, shared, candidates = load_frozen_sources(p32, p33)

    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
    import django
    django.setup()
    from django.apps import apps
    from django.db import connections, models, transaction

    Match = apps.get_model('football', 'Match')
    Team = apps.get_model('football', 'Team')
    Tournament = Match._meta.get_field('tournament').related_model
    ExternalMatchId = apps.get_model('football', 'ExternalMatchId')
    ProviderMatchLink = apps.get_model('provider_data', 'ProviderMatchLink')
    db = connections['default']
    if db.vendor != 'postgresql':
        raise RuntimeError('Requires PostgreSQL transaction-level READ ONLY guarantee')

    # SET TRANSACTION READ ONLY is the first SQL statement within this transaction.
    with transaction.atomic(using='default'):
        with db.cursor() as cursor:
            cursor.execute('SET TRANSACTION READ ONLY')
            cursor.execute('SHOW transaction_read_only')
            if cursor.fetchone()[0] != 'on':
                raise RuntimeError('Read-only PostgreSQL guard failed')
        ext_fks, external = map_rows(ExternalMatchId, 'external_id', Match, targets)
        link_fks, links = map_rows(ProviderMatchLink, 'external_match_id', Match, targets)
        canonical, scan_state = bounded_canonical_scan(Match, Team, Tournament, models)
        matches = find_candidates(targets, canonical) if scan_state == 'FULL_BOUNDED_SCAN' else {}

    counts = Counter()
    for mid in shared:
        opts = matches.get(mid, [])
        aligned = [x['temporal_alignment'] for x in opts]
        if len(opts) == 1 and aligned and aligned[0].startswith('CLOCK_ALIGNS_'):
            counts['ONE_TEXT_MATCH_CLOCK_ALIGNED'] += 1
        elif not opts:
            counts['NO_TEXT_MATCH'] += 1
        else:
            counts['AMBIGUOUS_OR_NOT_ALIGNED'] += 1

    # Labels are deliberately forensic candidates, not validated fixture mappings.
    output = {
        'protocol': 'LFA_P33_6_READ_ONLY_CROSSPROVIDER_FORENSIC',
        'generated_utc': datetime.now(timezone.utc).isoformat(),
        'p33_source_sha256': sha256(report_path.read_bytes()).hexdigest(),
        'shared_calendar_ids': len(shared),
        'provisional_prospective_ids': len(candidates),
        'p32_target_included': p32.TARGET['lfa_id'] in targets,
        'targets_examined': len(targets),
        'db_mode': 'POSTGRESQL_TRANSACTION_READ_ONLY',
        'external_match_id_fk_fields': ext_fks,
        'provider_match_link_fk_fields': link_fks,
        'external_id_exact_hits': external,
        'provider_match_link_exact_hits': links,
        'canonical_scan_state': scan_state,
        'canonical_rows_scanned': len(canonical),
        'text_and_clock_evidence_not_id_mapping': matches,
        'shared_conflict_classification': dict(counts),
        'restrictions': ['NO_NETWORK', 'NO_DB_WRITES', 'NO_MAPPING_WRITES',
                         'NO_RAW_MODIFICATIONS', 'NO_AUTOMATIC_DAY_CORRECTIONS',
                         'NO_MODEL_OR_PRODUCT_USE'],
    }
    # Django values() may contain datetime, Decimal, or UUID. Serialize them
    # into a plain forensic JSON document before immutable write_once().
    output = json.loads(json.dumps(output, ensure_ascii=False, default=str))
    print('===== LFA P33.6 CROSS-PROVIDER / READ ONLY =====')
    print('FROZEN SHA:', output['p33_source_sha256'])
    print('OVERLAP:', len(shared), 'PROSPECTIVE:', len(candidates),
          'UNIQUE_TARGETS:', len(targets))
    print('EXTERNAL MATCH DIRECT ID HITS:', len(external), 'match FK:', ext_fks)
    for row in external[:MAX_SHOW]:
        print(' EXTERNAL', row)
    print('PROVIDER MATCH LINK DIRECT ID HITS:', len(links), 'match FK:', link_fks)
    for row in links[:MAX_SHOW]:
        print(' LINK', row)
    print('CANONICAL SCAN:', scan_state, 'N=', len(canonical))
    print('OVERLAP DIAGNOSTICS:', dict(counts))
    print('EXAMPLES (non-authoritative names/clock candidates):')
    for mid in shared[:12]:
        print(' ', mid, targets[mid]['home'], '-', targets[mid]['away'],
              '=>', matches.get(mid, [])[:2])
    print('P32 DIRECT/TEXT:', p32.TARGET['lfa_id'],
          matches.get(p32.TARGET['lfa_id'], []))
    print('PROSPECTIVE WITH TEXT CANDIDATES:',
          sum(bool(matches.get(x['lfa_id'])) for x in candidates), '/', len(candidates))

    dest = p32.RUN.parent / 'p33_crossprovider_forensic_v1' / 'p33_6_readonly_report_v1.json'
    if dest.exists():
        print('REPORT ALREADY EXISTS (never overwritten):', dest)
    else:
        dest.parent.mkdir(parents=True, exist_ok=True)
        p32.p30.write_once(dest, output)
        print('IMMUTABLE REPORT:', dest)
    print('HTTP 0 / PostgreSQL READ ONLY / RAW UNCHANGED / MODEL 0 / PRODUCT 0')


if __name__ == '__main__':
    main()
