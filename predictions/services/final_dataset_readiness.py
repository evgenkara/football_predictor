"""ML-006B: blind metadata audit. Never invokes a dataset or model workflow."""
import ast
from pathlib import Path
from datetime import datetime, timedelta, timezone
from time import monotonic

from django.conf import settings
from django.db import DatabaseError, connection, transaction
from django.db.models import Case, CharField, Count, Exists, F, Max, Min, OuterRef, Q, Subquery, Value, When

from data_collector.models import ApiFootballHistoricalCursor
from football.models import ExternalMatchId, Match, RawMatchData
from predictions.services import frozen_1x2_protocol as frozen
from predictions.services.global_dataset import COLUMNS, SCHEMA_VERSION
from predictions.services.readiness import CORE, SCORED, PROVIDER, TrainingReadinessAudit, safe_failure

# Read the authoritative command declaration without importing provider clients.
_CURSOR_COMMAND = Path(__file__).resolve().parents[2] / 'data_collector/management/commands/collect_api_football_global.py'
CURSOR_KEY = next(ast.literal_eval(node.value) for node in ast.parse(_CURSOR_COMMAND.read_text()).body
                  if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'CURSOR_KEY' for t in node.targets))

START = datetime(2020, 1, 1, tzinfo=timezone.utc)
HOLDOUT = datetime(2025, 1, 1, tzinfo=timezone.utc)
END = datetime(2026, 1, 1, tzinfo=timezone.utc)
CURSOR_FIELDS = ('start_date', 'end_date', 'next_date', 'phase', 'dates_completed',
                 'started_at', 'updated_at', 'last_run_at', 'completed_at')
MISSING = (Q(home_team__isnull=True) | Q(away_team__isnull=True)
           | Q(tournament__isnull=True) | Q(season__isnull=True))
SEMANTICS = {
    'source': 'ML-002 GlobalDatasetBuilder._queryset/_batches/iter_rows; PointInTimeState',
    'history': 'All eligible canonical prior history across providers/competitions; no lower cutoff in history query.',
    'elo': 'All eligible prior canonical history warms recursive Elo, including before 2020.',
    'rolling': 'Overall and venue windows 5/10/20 and cumulative prior counts consume pre-2020 history.',
    'coverage': 'Historical API-Football MatchStatistics values feed coverage counts. Reader does not filter by raw normalization status; repairs can change compact inputs.',
    'timing': 'Results staged after emission; equal kickoff results committed only at next timestamp.',
    'limitation': 'Kickoff ordering does not establish historical availability of corrected/backfilled inputs.',
}
CONSISTENCY = ('ML-006C requires one stable logical database state: A. completed backfill + stable DB; '
               'or later B. explicitly consistent PostgreSQL snapshot / repeatable-read extraction. '
               'This audit uses short per-section transactions, does not implement extraction or pause collectors.')


def cursor_state(row):
    if row is None:
        return dict(available=False, internally_consistent=False, historical_backfill_ready=False,
                    reason='Authoritative historical cursor missing')
    total = (row['end_date'] - row['start_date']).days + 1
    completed = row['dates_completed']
    expected = (row['end_date'] - row['next_date']).days
    reached = row['next_date'] == row['start_date'] - timedelta(days=1)
    complete = row['phase'] == ApiFootballHistoricalCursor.Phase.COMPLETE
    consistent = (total > 0 and 0 <= completed <= total and completed == expected
                  and row['phase'] in ApiFootballHistoricalCursor.Phase.values
                  and (not complete or (reached and row['completed_at'] is not None))
                  and (complete or row['completed_at'] is None))
    return dict(row, available=True, total_archive_days=total, completed_days=completed,
                remaining_days=max(0, total-completed), progress_percent=round(100*completed/total, 2) if total > 0 else None,
                complete=complete and reached and consistent, internally_consistent=consistent,
                historical_backfill_ready=complete and reached and consistent,
                completion_transition_pending=reached and not complete)


def builder_compatibility(manifest):
    core = manifest['core_features']
    recipe = manifest['compact_recipe']
    sources = [name for name, _ in recipe['ordered_sources']]
    missing = sorted(set(core + sources) - set(COLUMNS))
    valid = (SCHEMA_VERSION == manifest['dataset_schema'] == 'global_api_football_v1'
             and (len(core), len(recipe['ordered_definitions']), manifest['feature_count']) == (130, 18, 148)
             and not missing)
    return dict(compatible=valid, dataset_schema=SCHEMA_VERSION, core=len(core),
                compact=len(recipe['ordered_definitions']), total=manifest['feature_count'],
                compact_recipe_identity=recipe['recipe_identity_sha256'],
                core_identity=manifest['core_identity_sha256'], missing_source_columns=missing)


def verdict(report):
    if not report['protocol']['verified'] or not report.get('builder_compatibility', {}).get('compatible', False):
        return 'BLOCKED_BY_PROTOCOL_DRIFT'
    if report['blockers']:
        return 'BLOCKED_BY_DATA_INTEGRITY'
    if not report.get('historical_backfill', {}).get('historical_backfill_ready', False):
        return ('WAITING_FOR_HISTORICAL_BACKFILL' if report.get('historical_backfill', {}).get('internally_consistent')
                else 'UNKNOWN')
    if report.get('unavailable') or report['snapshot_mutation_risk']['level'] != 'LOW':
        return 'UNKNOWN'
    return 'READY_FOR_FINAL_SNAPSHOT'


class FinalDatasetReadinessAudit:
    def __init__(self, *, cursor_key=CURSOR_KEY):
        self.cursor_key = cursor_key

    def read_cursor(self):
        return ApiFootballHistoricalCursor.objects.filter(key=self.cursor_key).values(*CURSOR_FIELDS).first()

    def section(self, calculate):
        # Own short transactions. PostgreSQL enforces read-only even if a helper regresses.
        def guard(execute, sql, params, many, context):
            verb = sql.lstrip().split(None, 1)[0].upper()
            if verb not in ('SELECT', 'SET', 'BEGIN', 'SAVEPOINT', 'RELEASE', 'ROLLBACK'):
                raise ValueError('Non-read-only audit statement rejected')
            if monotonic() - self.started > 120:
                raise TimeoutError()
            return execute(sql, params, many, context)
        with connection.execute_wrapper(guard), transaction.atomic():
            if connection.vendor == 'postgresql':
                with connection.cursor() as cursor:
                    cursor.execute('SET TRANSACTION READ ONLY')
                    cursor.execute("SET LOCAL statement_timeout = '15s'")
                    cursor.execute("SET LOCAL lock_timeout = '1s'")
            return calculate()

    def inventory(self, lower, upper):
        qs = Match.objects.order_by().filter(start_timestamp__gte=lower, start_timestamp__lt=upper)
        qs = qs.annotate(linked=Exists(ExternalMatchId.objects.filter(provider=PROVIDER, match_id=OuterRef('pk'))),
                         fixture=Exists(RawMatchData.objects.filter(provider=PROVIDER, data_type='fixture', match_id=OuterRef('pk'))))
        counts = qs.aggregate(canonical_rows=Count('pk'), api_football_linked=Count('pk', filter=Q(linked=True)),
            eligible_target_rows=Count('pk', filter=Q(linked=True) & CORE),
            incomplete_non_final_count=Count('pk', filter=~SCORED),
            missing_canonical_relations=Count('pk', filter=MISSING),
            missing_required_raw_fixture=Count('pk', filter=Q(linked=True, fixture=False)),
            first_kickoff=Min('start_timestamp'), last_kickoff=Max('start_timestamp'))
        return counts

    def train_inventory(self):
        result = self.inventory(START, HOLDOUT)
        # Five indexed range counts instead of a full archive ExtractYear/group sort.
        result['annual_row_counts'] = {str(y): Match.objects.filter(
            start_timestamp__gte=datetime(y, 1, 1, tzinfo=timezone.utc),
            start_timestamp__lt=datetime(y+1, 1, 1, tzinfo=timezone.utc)).count() for y in range(2020, 2025)}
        return result

    def holdout_inventory(self):
        result = self.inventory(HOLDOUT, END)
        stats = self.legacy.raw.filter(data_type='statistics', match__start_timestamp__gte=HOLDOUT,
                                     match__start_timestamp__lt=END)
        result['normalization'] = stats.aggregate(**{s: Count('pk', filter=Q(normalization_status=s))
            for s in ('success', 'empty', 'error', 'pending')})
        result['final_holdout_blind_inventory'] = True
        return result

    def quality(self, history=False):
        qs = Match.objects.order_by()
        qs = qs.filter(Q(start_timestamp__lt=END) | Q(start_timestamp__isnull=True)) if history else qs.filter(
            start_timestamp__gte=START, start_timestamp__lt=END)
        conditions = dict(missing_home_team=Q(home_team__isnull=True), missing_away_team=Q(away_team__isnull=True),
            missing_tournament=Q(tournament__isnull=True), missing_season=Q(season__isnull=True),
            null_kickoff=Q(start_timestamp__isnull=True), same_team=Q(home_team_id=F('away_team_id')),
            season_tournament_mismatch=~Q(season__tournament_id=F('tournament_id')),
            negative_score=Q(home_score__lt=0) | Q(away_score__lt=0),
            large_score_warning=Q(home_score__gt=20) | Q(away_score__gt=20))
        result = qs.aggregate(**{k: Count('pk', filter=v) for k, v in conditions.items()})
        links = ExternalMatchId.objects.filter(provider=PROVIDER, match_id__in=qs.values('pk')).order_by()
        result['multiple_provider_ids_per_match'] = links.values('match_id').annotate(n=Count('pk')).filter(n__gt=1).count()
        result['duplicate_provider_identity'] = links.values('external_id').annotate(n=Count('pk')).filter(n__gt=1).count()
        return result

    def kickoff_integrity(self):
        if connection.vendor != 'postgresql':
            return dict(nonfinite_kickoff=0, note='Synthetic SQLite timestamps; PostgreSQL isfinite check applies on production')
        table = connection.ops.quote_name(Match._meta.db_table)
        with connection.cursor() as cursor:
            cursor.execute(f'SELECT COUNT(*) FROM {table} WHERE NOT isfinite(start_timestamp)')
            return dict(nonfinite_kickoff=cursor.fetchone()[0])

    def errors(self):
        errors = RawMatchData.objects.filter(provider=PROVIDER, data_type='statistics', normalization_status='error').order_by()
        signature = Case(*[When(normalization_error__startswith=s+':', then=Value(s)) for s in
            ('ValueError', 'TypeError', 'KeyError', 'AttributeError', 'RuntimeError', 'IntegrityError')],
            default=Value('Other (message suppressed)'), output_field=CharField())
        period = Case(When(match__start_timestamp__gte=START, match__start_timestamp__lt=HOLDOUT, then=Value('TRAIN')),
                      When(match__start_timestamp__gte=HOLDOUT, match__start_timestamp__lt=END, then=Value('HOLDOUT')),
                      default=Value('OUTSIDE'), output_field=CharField())
        errors = errors.annotate(signature=signature, research_period=period,
            provider_external_id=Subquery(ExternalMatchId.objects.filter(provider=PROVIDER,
                match_id=OuterRef('match_id')).order_by('pk').values('external_id')[:1]))
        groups = list(errors.values('research_period', 'signature').annotate(count=Count('pk')).order_by('research_period', 'signature'))
        details = list(errors.order_by('match_id').values('match_id', 'match__start_timestamp',
            'match__tournament_id', 'match__tournament__name', 'provider_external_id', 'signature', 'research_period')[:101])
        return dict(count=sum(g['count'] for g in groups), grouped_signatures=groups,
                    affected_matches=details[:100], details_truncated=len(details)>100,
                    required_history_errors=errors.filter(Q(match__start_timestamp__lt=END) | Q(match__start_timestamp__isnull=True)).count(),
                    note='Statistics errors in pre-2026 history can change frozen compact coverage; missing/EMPTY statistics alone do not block.')

    def run(self):
        report = dict(audit_version='ml006b_final_dataset_readiness_v1', generated_at=datetime.now(timezone.utc),
            protocol=dict(protocol_id=frozen.PROTOCOL_ID, verified=False), final_holdout_blind_inventory=True,
            blockers=[], warnings=[], unavailable={}, point_in_time_semantics=SEMANTICS,
            snapshot_consistency_requirement=CONSISTENCY,
            snapshot_mutation_risk=dict(level='UNKNOWN', reasons=['Audit not completed']),
            final_test=dict(locked=True, evaluated=False, predictions_generated=False, outcome_distribution_exposed=False))
        try:
            manifest = frozen.require_final_holdout_protocol(frozen.PROTOCOL_ID)
            if (manifest['protocol_id'] != frozen.PROTOCOL_ID or manifest['status'] != frozen.STATUS
                    or manifest['final_test']['locked'] is not True or manifest['final_test']['evaluated'] is not False):
                raise frozen.FrozenProtocolError('Freeze lock/identity mismatch')
            report['builder_compatibility'] = builder_compatibility(manifest)
            report['protocol'].update(verified=True, status=manifest['status'], freeze_commit='d70143c')
        except (frozen.FrozenProtocolError, KeyError, ValueError):
            report['protocol']['failure'] = 'Frozen verification failed; no database audit performed'
        if not report['protocol']['verified'] or not report['builder_compatibility']['compatible']:
            report['verdict'] = 'BLOCKED_BY_PROTOCOL_DRIFT'
            return report
        if connection.vendor != 'postgresql' and not (getattr(settings, 'TEST_ONLY', False) and connection.vendor == 'sqlite'):
            raise ValueError('Requires PostgreSQL or isolated test SQLite')
        if connection.vendor == 'postgresql' and (connection.in_atomic_block
                or (connection.connection is not None and not connection.get_autocommit())):
            raise ValueError('Audit requires an autocommit connection')
        self.started = monotonic()
        self.legacy = TrainingReadinessAudit()
        for name, calculate in (
            ('historical_backfill', lambda: cursor_state(self.read_cursor())),
            ('database_inventory', lambda: dict(linked=self.legacy.universe.count(), eligible=self.legacy.universe.filter(CORE).count(),
                                              finished_scored=self.legacy.scored.count())),
            ('normalization', self.legacy.raw_coverage),
            ('train_inventory', self.train_inventory), ('final_holdout_inventory', self.holdout_inventory),
            ('research_range_inventory', lambda: self.inventory(START, END)),
            ('data_quality', self.quality), ('kickoff_integrity', self.kickoff_integrity), ('prior_history_quality', lambda: self.quality(history=True)),
            ('normalization_errors', self.errors),
            ('history_normalization_queue', lambda: dict(pending=RawMatchData.objects.filter(
                Q(match__start_timestamp__lt=END) | Q(match__start_timestamp__isnull=True),
                provider=PROVIDER, data_type='statistics', normalization_status='pending').count())),
            ('historical_backfill_after', lambda: cursor_state(self.read_cursor())),
        ):
            try:
                report[name] = self.section(calculate)
            except (DatabaseError, TimeoutError) as exc:
                report['unavailable'][name] = safe_failure(exc)
        if report.get('kickoff_integrity', {}).get('nonfinite_kickoff'):
            report['blockers'].append('Nonfinite canonical kickoff cannot establish point-in-time history')
        for name in ('train_inventory', 'final_holdout_inventory'):
            if name in report and report[name]['eligible_target_rows'] == 0:
                report['blockers'].append(name + ': no eligible target rows')
        if report.get('normalization', {}).get('unknown_normalization_status_count'):
            report['unavailable']['normalization_status'] = {'reason': 'Unrecognized statistics normalization states'}
        history = report.get('historical_backfill', {})
        if history and not history['internally_consistent']:
            report['blockers'].append('Cannot establish internally consistent authoritative archive state')
        for section in ('data_quality', 'prior_history_quality'):
            for key, count in report.get(section, {}).items():
                if count:
                    # ML-002 excludes malformed rows and deterministically chooses first alias.
                    destination = 'warnings' if key in ('same_team', 'season_tournament_mismatch', 'negative_score',
                                                        'large_score_warning', 'multiple_provider_ids_per_match') else 'blockers'
                    report[destination].append(f'{section}.{key}: {count}')
        if report.get('normalization_errors', {}).get('required_history_errors'):
            report['blockers'].append('Unresolved statistics normalization errors affect required compact history inputs')
        reasons = []
        if history and not history.get('historical_backfill_ready'):
            reasons.append('Historical backfill incomplete or inconsistent')
        if (report.get('normalization', {}).get('normalization', {}).get('pending')
                or report.get('history_normalization_queue', {}).get('pending')):
            reasons.append('Statistics normalization queue pending')
        after = report.get('historical_backfill_after', {})
        changed = bool(history and after and history != after)
        if changed:
            reasons.append('Authoritative cursor/state changed during audit')
        now = datetime.now(timezone.utc)
        recent = any(after.get(k) and now-after[k] < timedelta(minutes=15) for k in ('updated_at', 'last_run_at'))
        if recent:
            reasons.append('Collector state updated within 15 minutes (activity signal, not proof of running process)')
        report['snapshot_mutation_risk'] = dict(level='ACTIVE' if reasons else 'UNKNOWN' if report['unavailable'] else 'LOW',
            reasons=reasons or ['No mutation signal observed; per-section reads cannot prove global DB stability'],
            cursor_changed_during_audit=changed, recent_activity_window_minutes=15)
        report['warnings'].append('Optional missing/EMPTY statistics are not blockers. LOW risk is not a consistent snapshot guarantee.')
        report['verdict'] = verdict(report)
        return report
