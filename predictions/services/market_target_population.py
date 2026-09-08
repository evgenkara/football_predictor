"""ML-007A2 streaming target-only audit. Never imports Django or loads .env."""
import argparse
import csv
import hashlib
import json
import math
import resource
import sqlite3
import subprocess
import tempfile
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic

from predictions.services.market_score_source import (
    START, END, SCORE_CONTRACT_VERSION, TerminalClass, development_kickoff, resolve_market_score,
)
from predictions.services.market_targets import TARGET_REGISTRY_VERSION, TARGET_SPECS, market_targets, target_registry

MARKETS = tuple(s.target_id for s in TARGET_SPECS)
LABELS = dict(zip(MARKETS, ('btts_yes', *(s.lower() for s in MARKETS[1:]))))
COLUMNS = ('match_id', 'kickoff', 'provider', 'provider_external_id', 'market_raw_source_id',
           'raw_fetched_at', 'source_payload_sha256', 'score_contract_version', 'target_registry_version',
           'provider_status_short', 'terminal_class', 'regulation_score_available', 'market_target_eligible',
           'eligibility', 'semantic_status', 'unavailable_reason', 'regulation_home_goals',
           'regulation_away_goals', *LABELS.values())
BLOCKING_REASONS = {'FIXTURE_ID_MISMATCH', 'KICKOFF_MISMATCH', 'MISSING_CANONICAL_IDENTITY',
                    'CANONICAL_IDENTITY_MISMATCH', 'DUPLICATE_RAW_FIXTURE', 'INVALID_EXTERNAL_IDENTITY',
                    'RAW_KICKOFF_OUTSIDE_DEVELOPMENT', 'UNKNOWN_PROVIDER_STATUS', 'TARGET_FORMULA_FAILURE',
                    'PAYLOAD_HASH_MISSING', 'DUPLICATE_EXTERNAL_IDENTITY', 'MISSING_RAW_FETCHED_AT',
                    'TARGET_EMITTED_WITH_UNRESOLVED_PROVENANCE', 'RAW_SOURCE_IDENTITY_MISMATCH'}
QUARANTINE_REASON = 'RAW_KICKOFF_PROVENANCE_UNRESOLVED'
HARD_PROVENANCE_REASONS = BLOCKING_REASONS - {'UNKNOWN_PROVIDER_STATUS', 'TARGET_FORMULA_FAILURE'}


def sha256(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def identity_update(digest, value):
    digest.update((str(value) + '\n').encode('ascii'))


def identities(path):
    """Project identity only; legacy CSV outcome columns are never interpreted."""
    with Path(path).open(newline='', encoding='utf-8') as stream:
        reader = csv.DictReader(stream)
        required = {'match_id', 'start_timestamp', 'tournament_id', 'api_football_fixture_id'}
        if not required <= set(reader.fieldnames or ()):
            raise ValueError('Missing feature identity columns')
        for row in reader:
            kickoff = development_kickoff(row['start_timestamp'])
            mid = row['match_id']
            if not mid.isascii() or not mid.isdecimal() or int(mid) <= 0 or str(int(mid)) != mid:
                raise ValueError('Invalid canonical CSV match identity')
            yield {'match_id': int(mid), 'kickoff': kickoff, 'tournament_id': row['tournament_id'],
                   'external_id': row['api_football_fixture_id']}


class PostgresSource:
    """One repeatable-read, server-enforced read-only transaction, rolled back on exit.

    libpq PG* environment is supplied externally. No application settings/.env.
    Full raw data is fetched only after canonical and projected raw date guards.
    """
    def __enter__(self):
        import psycopg
        self.connection = psycopg.connect('')
        self.connection.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        return self

    def __exit__(self, *exc):
        self.connection.rollback()
        self.connection.close()

    def fetch(self, rows):
        ids = [r['match_id'] for r in rows]
        # psycopg returns session-zone datetimes. During a DST fold, Python's
        # cross-zone equality can reject the SAME instant. Compare UTC instants
        # exactly, retaining the tournament check and all identity guards.
        canonical = {r[0]: (development_kickoff(r[1]), r[2]) for r in self.connection.execute(
            'SELECT id, start_timestamp, tournament_id FROM football_match '
            'WHERE id = ANY(%s) AND start_timestamp >= %s AND start_timestamp < %s', (ids, START, END))}
        mappings = {}
        for mid, external in self.connection.execute(
                'SELECT match_id, external_id FROM football_externalmatchid '
                "WHERE match_id = ANY(%s) AND provider = 'api_football'", (list(canonical),)):
            mappings.setdefault(mid, []).append(external)
        metadata = {}
        for raw_id, mid, fetched, date, length in self.connection.execute(
                "SELECT id, match_id, fetched_at, data #>> '{response,0,fixture,date}', "
                "CASE WHEN jsonb_typeof(data->'response') = 'array' THEN jsonb_array_length(data->'response') END "
                "FROM football_rawmatchdata WHERE match_id = ANY(%s) "
                "AND provider = 'api_football' AND data_type = 'fixture'", (list(canonical),)):
            metadata.setdefault(mid, []).append((raw_id, fetched, date, length))
        result, approved = {}, []
        for row in rows:
            mid = row['match_id']
            item = result[mid] = {'reason': None, 'matched_raw': bool(metadata.get(mid)),
                                  'duplicate_raw': len(metadata.get(mid, [])) > 1}
            if mid not in canonical:
                item['reason'] = 'MISSING_CANONICAL_IDENTITY'
            elif canonical[mid] != (development_kickoff(row['kickoff']), int(row['tournament_id'])):
                item['reason'] = 'CANONICAL_IDENTITY_MISMATCH'
            elif len(mappings.get(mid, [])) > 1:
                item['reason'] = 'DUPLICATE_EXTERNAL_IDENTITY'
            elif mappings.get(mid) != [row['external_id']] or not row['external_id'].isascii() or not row['external_id'].isdecimal() or int(row['external_id']) <= 0:
                item['reason'] = 'INVALID_EXTERNAL_IDENTITY'
            elif not metadata.get(mid):
                item['reason'] = ('RAW_SOURCE_IDENTITY_MISMATCH' if self._raw_attachments(row['external_id'])
                                  else 'MISSING_RAW_FIXTURE')
            elif len(metadata[mid]) != 1:
                item['reason'] = 'DUPLICATE_RAW_FIXTURE'
            else:
                raw_id, fetched, date, length = metadata[mid][0]
                item.update(raw_id=raw_id, fetched_at=fetched.isoformat())
                if length != 1:
                    item['reason'] = 'EXPECTED_SINGLE_FIXTURE'
                elif date is None:
                    item['reason'] = 'MISSING_RAW_KICKOFF'
                else:
                    try:
                        stamp = datetime.fromisoformat(date)
                    except (TypeError, ValueError):
                        item['reason'] = 'INVALID_RAW_KICKOFF'
                    else:
                        try:
                            stamp = development_kickoff(stamp)
                        except ValueError:
                            item['reason'] = 'RAW_KICKOFF_OUTSIDE_DEVELOPMENT'
                        else:
                            item['raw_kickoff_differs'] = stamp != development_kickoff(row['kickoff'])
                            approved.append(raw_id)
        if approved:
            for mid, payload in self.connection.execute(
                    'SELECT match_id, data FROM football_rawmatchdata WHERE id = ANY(%s)', (approved,)):
                result[mid]['payload'] = payload
        for row in rows:
            item = result[row['match_id']]
            if item.get('raw_kickoff_differs'):
                self._classify_raw_kickoff(row, item)
        return result

    def _classify_raw_kickoff(self, identity, item):
        """Quarantine only after forward, reverse and raw identity proof in this snapshot.

        No historical cause is inferred. Only scalar metadata is selected for
        alternate attachments, including outside-development attachments; their
        payloads/status/scores are never loaded.
        """
        source = resolve_market_score(canonical_match_id=identity['match_id'],
            provider_external_id=identity['external_id'], kickoff=identity['kickoff'],
            raw_source_id=item['raw_id'], payload=item['payload'])
        if source.reasons != ('KICKOFF_MISMATCH',):
            # An invalid envelope cannot prove fixture identity. Do not turn a
            # known date mismatch into a non-blocking semantic rejection.
            item['reason'] = next((r for r in source.reasons if r in BLOCKING_REASONS), 'KICKOFF_MISMATCH')
            return
        external = identity['external_id']
        links = list(self.connection.execute(
            "SELECT match_id, external_id FROM football_externalmatchid "
            "WHERE provider = 'api_football' AND external_id = %s", (external,)))
        if links != [(identity['match_id'], external)]:
            item['reason'] = 'DUPLICATE_EXTERNAL_IDENTITY'
            return
        attachments = self._raw_attachments(external)
        if attachments != [(item['raw_id'], identity['match_id'])]:
            item['reason'] = 'DUPLICATE_RAW_FIXTURE'
            return
        item['reason'] = QUARANTINE_REASON
        item['source_payload_sha256'] = source.source_payload_sha256

    def _raw_attachments(self, external):
        return list(self.connection.execute(
            "SELECT id, match_id FROM football_rawmatchdata "
            "WHERE provider = 'api_football' AND data_type = 'fixture' AND ("
            "data #>> '{parameters,id}' = %s OR EXISTS ("
            "SELECT 1 FROM jsonb_array_elements(CASE WHEN jsonb_typeof(data->'response') = 'array' "
            "THEN data->'response' ELSE '[]'::jsonb END) AS fixture_row "
            "WHERE fixture_row #>> '{fixture,id}' = %s))", (external, external)))


def resolve_row(identity, item):
    development_kickoff(identity['kickoff'])  # before touching even injected raw payloads
    row = dict.fromkeys(COLUMNS, None)
    row.update(match_id=identity['match_id'], kickoff=identity['kickoff'].isoformat(), provider='api_football',
               provider_external_id=identity['external_id'], market_raw_source_id=item.get('raw_id'),
               raw_fetched_at=item.get('fetched_at'), score_contract_version=SCORE_CONTRACT_VERSION,
               target_registry_version=TARGET_REGISTRY_VERSION, terminal_class='UNKNOWN',
               regulation_score_available=0, market_target_eligible=0, eligibility='UNAVAILABLE',
               semantic_status='UNAVAILABLE', source_payload_sha256=item.get('source_payload_sha256'))
    reasons = [item['reason']] if item.get('reason') else []
    diagnostics = Counter()
    if not reasons:
        source = resolve_market_score(canonical_match_id=identity['match_id'],
            provider_external_id=identity['external_id'], kickoff=identity['kickoff'],
            raw_source_id=item['raw_id'], payload=item['payload'])
        targets = market_targets(source)
        reasons = targets['reason']
        row.update(source_payload_sha256=source.source_payload_sha256,
                   provider_status_short=source.provider_status_short, terminal_class=source.terminal_class,
                   semantic_status=source.semantic_status,
                   regulation_score_available=int(source.regulation_score_available))
        # Diagnostics only after the contract's raw date guard. No alternative resolver/formula.
        if any(reason.startswith('INVALID_') for reason in reasons) and source.source_payload_sha256:
            raw = item['payload']['response'][0]
            score = raw.get('score')
            pairs = [raw.get('goals')]
            if isinstance(score, dict):
                pairs.extend(score.get(p) for p in ('halftime', 'fulltime', 'extratime', 'penalty'))
                fulltime = score.get('fulltime')
                diagnostics['non_integer_regulation_score'] = int(isinstance(fulltime, dict) and any(
                    v is not None and type(v) is not int for v in (fulltime.get('home'), fulltime.get('away'))))
            diagnostics['invalid_negative_score'] = int(any(type(v) in (int, float) and v < 0
                for p in pairs if isinstance(p, dict) for v in (p.get('home'), p.get('away'))))
        if targets['available']:
            if reasons or not source.market_target_eligible:
                reasons = ['TARGET_EMITTED_WITH_UNRESOLVED_PROVENANCE']
            elif not item.get('fetched_at'):
                reasons = ['MISSING_RAW_FETCHED_AT']
            elif not source.source_payload_sha256:
                reasons = ['PAYLOAD_HASH_MISSING']
            elif set(targets['targets']) != set(MARKETS) or any(type(v) is not int or v not in (0, 1) for v in targets['targets'].values()):
                reasons = ['TARGET_FORMULA_FAILURE']
            else:
                row.update(eligibility='SAFE_TARGET', market_target_eligible=1,
                           regulation_home_goals=source.regulation.home, regulation_away_goals=source.regulation.away)
                row.update({LABELS[k]: v for k, v in targets['targets'].items()})
    row['unavailable_reason'] = '|'.join(reasons)
    return row, reasons, diagnostics


def balance(n, positive, total):
    return dict(eligible=n, unavailable=total-n, coverage=n/total if total else None,
                positive=positive, negative=n-positive, positive_rate=positive/n if n else None)


def build_population(source_csv, sidecar, metadata_path, audit_path, source_factory, *, batch_size=500,
                     expected_rows=708312, git_commit=None):
    if not 1 <= batch_size <= 5000:
        raise ValueError('Batch size must be 1..5000')
    started = monotonic()
    paths = list(map(Path, (source_csv, sidecar, metadata_path, audit_path)))
    if len({p.resolve() for p in paths}) != 4 or any(p.exists() for p in paths[1:]):
        raise ValueError('Outputs must be distinct new files; existing snapshots are never overwritten')
    source_csv, sidecar, metadata_path, audit_path = paths
    source_hash = sha256(source_csv)
    feature_digest = hashlib.sha256()
    total = duplicates = 0
    # Disk-backed identity uniqueness; RAM does not grow with feature population.
    with tempfile.TemporaryDirectory(prefix='ml007a2-') as temporary:
        index = sqlite3.connect(str(Path(temporary) / 'identity.sqlite'))
        try:
            index.execute('CREATE TABLE identity (id INTEGER PRIMARY KEY)')
            for identity in identities(source_csv):
                total += 1
                identity_update(feature_digest, identity['match_id'])
                try:
                    index.execute('INSERT INTO identity VALUES (?)', (identity['match_id'],))
                except sqlite3.IntegrityError:
                    duplicates += 1
        finally:
            index.close()
    load_seconds = monotonic() - started
    reasons, quality, statuses, short_statuses = Counter(), Counter(), {}, Counter()
    reason_combinations = Counter()
    tournaments, years = Counter(), Counter()
    positives = Counter()
    year_positive = {str(y): Counter() for y in range(2020, 2025)}
    year_safe = Counter()
    joint = {a: Counter() for a in MARKETS}
    safe = matched = count = 0
    db_seconds = calc_seconds = write_seconds = 0.0
    side_digest = hashlib.sha256()
    for path in paths[1:]:
        path.parent.mkdir(parents=True, exist_ok=True)
    # Exclusive creation prevents accidental replacement of an earlier snapshot.
    with sidecar.open('x', newline='', encoding='utf-8') as stream, source_factory() as source:
        writer = csv.DictWriter(stream, fieldnames=COLUMNS)
        writer.writeheader()
        iterator = iter(identities(source_csv))
        while True:
            batch = []
            for _ in range(batch_size):
                identity = next(iterator, None)
                if identity is None:
                    break
                batch.append(identity)
            if not batch:
                break
            tick = monotonic()
            items = source.fetch(batch)
            db_seconds += monotonic() - tick
            for identity in batch:
                tick = monotonic()
                item = items[identity['match_id']]
                row, issues, diagnostic = resolve_row(identity, item)
                count += 1
                identity_update(side_digest, row['match_id'])
                matched += int(item.get('matched_raw', False))
                reasons.update(issues)
                if issues:
                    reason_combinations['|'.join(sorted(issues))] += 1
                quality.update(diagnostic)
                quality['payload_hash_missing'] += int(item.get('matched_raw', False) and not row['source_payload_sha256'])
                quality['duplicate_api_football_fixture_source'] += int(item.get('duplicate_raw', False))
                quality['semantic_ambiguity'] += int(row['semantic_status'] == 'AMBIGUOUS')
                year = str(identity['kickoff'].year)
                years[year] += 1
                status = statuses.setdefault(str(row['terminal_class']), Counter(rows=0, safe_market_target_rows=0, unavailable_rows=0))
                status['rows'] += 1
                short_statuses[row['provider_status_short'] or 'UNRESOLVED'] += 1
                eligible = row['market_target_eligible']
                status['safe_market_target_rows' if eligible else 'unavailable_rows'] += 1
                if eligible:
                    safe += 1
                    year_safe[year] += 1
                    tournaments[identity['tournament_id']] += 1
                    for a in MARKETS:
                        positives[a] += row[LABELS[a]]
                        year_positive[year][a] += row[LABELS[a]]
                        for b in MARKETS:
                            joint[a][b] += row[LABELS[a]] * row[LABELS[b]]
                calc_seconds += monotonic() - tick
                tick = monotonic()
                writer.writerow(row)
                write_seconds += monotonic() - tick
    identity_equal = count == total and side_digest.digest() == feature_digest.digest()
    blockers = sorted(set(reasons) & BLOCKING_REASONS)
    if duplicates:
        blockers.append('DUPLICATE_FEATURE_MATCH_IDS')
    if total != expected_rows:
        blockers.append('UNEXPECTED_FEATURE_ROW_COUNT')
    if not identity_equal or sha256(source_csv) != source_hash:
        blockers.append('SOURCE_IDENTITY_OR_CONTENT_CHANGED')
    if not safe or any(not year_safe[str(y)] for y in range(2020, 2025)):
        blockers.append('NO_SAFE_POPULATION_IN_ONE_OR_MORE_DEVELOPMENT_YEARS')
    correlation, overlap = {}, {}
    for a in MARKETS:
        correlation[a], overlap[a] = {}, {}
        for b in MARKETS:
            denominator = math.sqrt(positives[a]*(safe-positives[a])*positives[b]*(safe-positives[b]))
            correlation[a][b] = (safe*joint[a][b]-positives[a]*positives[b])/denominator if denominator else None
            overlap[a][b] = dict(joint_positive=joint[a][b], conditioning_positive=positives[b],
                                probability=joint[a][b]/positives[b] if positives[b] else None)
    target_blockers = {a: [*blockers, *(['ONLY_ONE_OBSERVED_CLASS'] if safe and positives[a] in (0, safe) else [])]
                       for a in MARKETS}
    verdict = 'BLOCKED' if target_blockers['BTTS'] or target_blockers['OVER_2_5'] else 'READY_FOR_MULTI_MARKET_BASELINES'
    metadata = dict(snapshot='PROVISIONAL_DEVELOPMENT_TARGET_SNAPSHOT', generated_at=datetime.now(timezone.utc).isoformat(),
        development_source_csv_sha256=source_hash, target_sidecar_sha256=sha256(sidecar), row_count=count,
        date_from=START.isoformat(), date_to_exclusive=END.isoformat(), score_contract_version=SCORE_CONTRACT_VERSION,
        target_registry_version=TARGET_REGISTRY_VERSION, git_commit=git_commit,
        boolean_encoding='0=false/negative; 1=true/positive; empty=unavailable',
        identity_hash_semantics='SHA256 of ordered canonical decimal match_id followed by LF, including duplicates',
        payload_provenance_semantics='ML-007A1 canonical JSON SHA256 of exact raw fixture envelope; raw ID and fetched_at; '
            'read-only repeatable-read extraction. Missing hash for rejected pre-provenance sources is explicit. '
            'Historical backfill continues; feature history and this snapshot are provisional, not immutable production data.')
    quality.update(source_csv_duplicate_match_ids=duplicates, missing_canonical_identity=reasons['MISSING_CANONICAL_IDENTITY'],
        missing_raw_fixture=reasons['MISSING_RAW_FIXTURE'],
        target_formula_failure=reasons['TARGET_FORMULA_FAILURE'])
    for name in ('invalid_negative_score', 'non_integer_regulation_score'):
        quality.setdefault(name, 0)
    report = dict(status='MULTI_MARKET_TARGET_POPULATION_AUDIT', snapshot=metadata['snapshot'], metadata=metadata,
        population=dict(feature_rows=total, unique_match_ids=total-duplicates, sidecar_rows=count, identity_equal=identity_equal,
            feature_match_ids_sha256=feature_digest.hexdigest(), sidecar_match_ids_sha256=side_digest.hexdigest(),
            matched_to_raw_fixture=matched, unmatched=total-matched, duplicate_identity_anomalies=duplicates),
        status_semantics={str(c): dict(statuses.get(str(c), dict(rows=0, safe_market_target_rows=0, unavailable_rows=0))) for c in TerminalClass},
        provider_status_counts=dict(short_statuses), unavailable_reasons=dict(reasons), data_quality=dict(quality),
        hard_provenance_blockers={k: v for k, v in sorted(reasons.items()) if k in HARD_PROVENANCE_REASONS},
        quarantined_provenance_unavailable={k: v for k, v in sorted(reasons.items()) if k == QUARANTINE_REASON},
        semantic_unavailable={k: v for k, v in sorted(reasons.items())
                              if k not in BLOCKING_REASONS and k != QUARANTINE_REASON},
        other_blocking_reasons={k: v for k, v in sorted(reasons.items())
                                if k in BLOCKING_REASONS - HARD_PROVENANCE_REASONS},
        unavailable_reconciliation=reconcile_reasons(reason_combinations),
        targets={a: dict(**balance(safe, positives[a], total), verdict='BLOCKED' if target_blockers[a] else 'READY_FOR_DEVELOPMENT_MODELING',
                         blockers=target_blockers[a]) for a in MARKETS},
        yearly={str(y): {a: balance(year_safe[str(y)], year_positive[str(y)][a], years[str(y)]) for a in MARKETS} for y in range(2020, 2025)},
        association_label='POST-MATCH TARGET ASSOCIATION; NOT PREDICTIVE PERFORMANCE; not same-match parlay pricing',
        overlap_condition='matrix[a][b] = P(a=1 | b=1), common eligible rows only', overlap=overlap,
        binary_phi_pearson=correlation, common_eligible_rows=safe,
        correlation_null_semantics='undefined when either binary outcome has zero variance',
        tournament_concentration=dict(tournaments_represented=len(tournaments),
            **{f'top{n}_share': sum(v for _, v in tournaments.most_common(n))/safe if safe else None for n in (1, 5, 10)},
            top_10=[dict(tournament_id=k, rows=v) for k, v in tournaments.most_common(10)]),
        target_registry=target_registry(), blockers=blockers, overall_verdict=verdict,
        readiness_scope='Verified FT subset only; supported contract exclusions remain explicit. Requires safe rows in every development year and no provenance/unknown-status blockers and both binary classes observed; no minimum positive rate. Class imbalance is descriptive.',
        safety=dict(holdout_2025='UNTOUCHED', db_writes=0, external_api_requests=0, model_fits=0, probability_generation=0),
        runtime=dict(csv_identity_load_seconds=load_seconds, db_extraction_seconds=db_seconds,
            target_calculation_seconds=calc_seconds, write_seconds=write_seconds, total_seconds=monotonic()-started,
            peak_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss),
        report_paths=dict(sidecar=str(sidecar), metadata=str(metadata_path), audit=str(audit_path)))
    for path, value in ((metadata_path, metadata), (audit_path, report)):
        with path.open('x', encoding='utf-8') as stream:
            json.dump(value, stream, indent=2, allow_nan=False)
            stream.write('\n')
    return report


def reconcile_reasons(combinations):
    """Exclusive combinations partition rows; marginal reasons count events."""
    return dict(unique_unavailable_rows=sum(combinations.values()),
        reason_event_count=sum(len(k.split('|')) * n for k, n in combinations.items()),
        multi_reason_rows=sum(n for k, n in combinations.items() if '|' in k),
        exclusive_reason_counts=dict(sorted(combinations.items())),
        semantics='Each row belongs to one sorted reason combination. Marginal unavailable_reasons overlap.')


def print_report(report):
    print('MAGICSCORE MARKET TARGET POPULATION\n\nSOURCE FEATURE DATASET')
    print('rows:', report['population']['feature_rows'])
    print('identity hash:', report['population']['feature_match_ids_sha256'])
    print('\nSCORE CONTRACT\n' + SCORE_CONTRACT_VERSION + '\n\nSTATUS SEMANTICS')
    print(json.dumps(report['provider_status_counts'], sort_keys=True))
    print('\nTARGET              ELIGIBLE   COVERAGE   POS RATE   VERDICT')
    for name, values in report['targets'].items():
        fmt = lambda v: f'{v:.4%}' if v is not None else 'N/A'
        print(f"{name:19} {values['eligible']:9} {fmt(values['coverage']):>10} {fmt(values['positive_rate']):>10} {values['verdict']}")
    print('\nUNAVAILABLE REASONS\n' + json.dumps(report['unavailable_reasons'], sort_keys=True))
    for name in ('hard_provenance_blockers', 'quarantined_provenance_unavailable', 'semantic_unavailable'):
        print(name + ': ' + json.dumps(report[name], sort_keys=True))
    print('UNAVAILABLE ROWS / REASON EVENTS\n' + json.dumps(report['unavailable_reconciliation'], sort_keys=True))
    print('\nTARGET IDENTITY\nsidecar rows:', report['population']['sidecar_rows'])
    print('SHA256:', report['metadata']['target_sidecar_sha256'])
    print('\nOVERALL VERDICT\n' + report['overall_verdict'])
    print('Blockers:', ', '.join(report['blockers']) or 'None')
    print('\n2025: UNTOUCHED\n' + json.dumps(report['report_paths'], indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', default='datasets/ml003b_core_train2020_2023_validation2024.csv')
    parser.add_argument('--sidecar', default='datasets/ml007a2_market_targets_2020_2024.csv')
    parser.add_argument('--metadata', default='datasets/ml007a2_market_targets_2020_2024.report.json')
    parser.add_argument('--audit', default='artifacts/ml/ml007a2_market_target_population.json')
    parser.add_argument('--batch-size', type=int, default=500)
    args = parser.parse_args()
    commit = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()
    report = build_population(args.source, args.sidecar, args.metadata, args.audit, PostgresSource,
                              batch_size=args.batch_size, git_commit=commit)
    print_report(report)
    return 2 if report['overall_verdict'] == 'BLOCKED' else 0


if __name__ == '__main__':
    raise SystemExit(main())
