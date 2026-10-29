"""Permanent post-backfill policy; no database, provider calls or credentials."""
from datetime import date, timedelta
import json

POLICY_VERSION = 'api-football-archive-closure-v1'
BUDGET_MODE = 'LIVE_RESEARCH'
HISTORICAL_MODE = 'REPAIR_ONLY'
CURSOR_KEY = 'api_football_global_history_v1'
PROVIDER_LIMIT = 7500
SAFETY_RESERVE = 1000
LIVE_CONSUMERS = (
    'recent',
    'predictions',
    'injuries',
    'odds',
    'odds_retry',
    'odds_m20',
    'match_center',
)
BUDGETS = dict(
    recent=400,
    predictions=1000,
    injuries=1200,
    odds=600,
    odds_retry=1800,
    odds_m20=1200,
    historical=0,
    historical_repair=100,
)
RAW_TYPES = ('fixture', 'event', 'statistics', 'lineups', 'players')


def completion_blockers(cursor):
    """Completion means the exact backwards traversal sentinel, not phase alone."""
    if cursor is None:
        return ['missing_cursor']
    if cursor.phase != 'complete':
        return ['phase_not_complete']
    start, end, next_day = cursor.start_date, cursor.end_date, cursor.next_date
    if not all(type(d) is date for d in (start, end, next_day)) or end < start:
        return ['invalid_archive_dates']
    blockers = []
    if next_day != start - timedelta(days=1):
        blockers.append('invalid_completion_sentinel')
    if cursor.dates_completed != (end - start).days + 1:
        blockers.append('incomplete_day_count')
    if getattr(cursor, 'current_fixture_ids', None) != []:
        blockers.append('unfinished_fixture_block')
    if not getattr(cursor, 'completed_at', None):
        blockers.append('missing_completion_timestamp')
    if getattr(cursor, 'last_error', ''):
        blockers.append('cursor_error')
    return blockers


if __name__ == '__main__':
    print(json.dumps(BUDGETS, sort_keys=True))
