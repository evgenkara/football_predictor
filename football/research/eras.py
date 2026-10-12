"""Deployment evidence, not commit dates; half-open UTC decision eras."""
from datetime import datetime, timezone

POST_A5_AT = datetime(2026, 9, 12, 5, 52, 52, 742979, tzinfo=timezone.utc)
BOUNDARY_PROVENANCE = {
    'event': 'First actual A5 collection start (bounded production run)',
    'journal': 'logs/api_football_odds_runs.jsonl',
    'record_sha256': 'bb908ae8995dd38de2fd0ee9ef645aa2f88222ded7ed5ca2bef4243c0b00e3b0',
    'retained_evidence': 'docs/value/bv002a5_measurements_20260912.json',
    'signoff': 'docs/value/bv002a_final_closure.md',
    'requests': 13, 'first_attempts': 9, 'retry_attempts': 3,
}


def research_era(decision_at):
    if decision_at is None:
        return 'UNOBSERVED'
    try:
        value = datetime.fromisoformat(decision_at) if isinstance(decision_at, str) else decision_at
        if value.tzinfo is None:
            return 'INVALID_DECISION'
        return 'POST_A5' if value >= POST_A5_AT else 'PRE_A5'
    except (TypeError, ValueError, AttributeError):
        return 'INVALID_DECISION'


def filter_decisions(rows, decision_after=None, decision_before=None, era=None):
    from football.research.cohort import dt
    after = dt(decision_after) if decision_after else None
    before = dt(decision_before) if decision_before else None
    if after and before and after >= before:
        raise ValueError('decision-after must precede decision-before')
    if era and era not in ('POST_A5', 'PRE_A5', 'UNOBSERVED', 'INVALID_DECISION'):
        raise ValueError('Unknown research era')
    result = []
    for row in rows:
        if era and research_era(row['decision_at']) != era:
            continue
        if after or before:
            if research_era(row['decision_at']) in ('UNOBSERVED', 'INVALID_DECISION'):
                continue
            t = dt(row['decision_at'])
            if after and t < after or before and t >= before:
                continue
        result.append(row)
    return result
