"""Operator-only BV-002A audit: python -m scripts.run_bv002a --operator-live.

Uses a manually configured libpq read-only service. Never loads Django/.env.
Only this explicit mode connects; stdout contains compact sanitized aggregate JSON.
"""
import argparse
from datetime import datetime, timezone
import json

from predictions.services.live_odds_audit import START, audit

COLUMNS = ('id', 'match_id', 'fixture_id', 'snapshot_label', 'kickoff', 'captured_at',
           'hours_to_kickoff', 'available', 'source_updated_at', 'bookmaker_count', 'bet_count', 'raw_data')
SQL = """SELECT id, match_id, fixture_id, snapshot_label, kickoff, captured_at,
 hours_to_kickoff, available, source_updated_at, bookmaker_count, bet_count, raw_data
 FROM public.predictions_apifootballoddssnapshot
 WHERE kickoff >= %s ORDER BY id"""


def read_only_audit(connection):
    """Fresh dedicated non-autocommit connection. Fixed SELECT, always rollback."""
    try:
        if connection.autocommit:
            raise ValueError('Dedicated transactional connection required')
        with connection.cursor() as cursor:
            cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
            cursor.execute("SET LOCAL statement_timeout = '60s'")
            cursor.execute("SET LOCAL lock_timeout = '5s'")
            cursor.execute("SET LOCAL idle_in_transaction_session_timeout = '120s'")
            cursor.execute('SHOW transaction_read_only')
            if cursor.fetchone()[0] != 'on':
                raise ValueError('Read-only required')
            cursor.execute('SHOW transaction_isolation')
            if cursor.fetchone()[0] != 'repeatable read':
                raise ValueError('Repeatable read required')
        # A server-side cursor bounds raw payload memory to a small batch.
        with connection.cursor(name='bv002a_readonly') as cursor:
            cursor.execute(SQL, (START,))
            def rows():
                while batch := cursor.fetchmany(32):
                    for values in batch:
                        yield dict(zip(COLUMNS, values))
            report = audit(rows())
            report['transaction'] = 'REPEATABLE READ READ ONLY ROLLBACK'
            return report
    finally:
        connection.rollback()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--operator-live', action='store_true', required=True)
    parser.parse_args()
    connection = None
    try:
        import psycopg
        connection = psycopg.connect(service='magicscore_bv002a_readonly', autocommit=False,
            connect_timeout=10, options='-c default_transaction_read_only=on')
        report = read_only_audit(connection)
        report['audit_finished_at'] = datetime.now(timezone.utc).isoformat()
        print(json.dumps(report, sort_keys=True, separators=(',', ':'), allow_nan=False))
    except Exception:
        # Do not expose connection details, raw payloads or credentials in exceptions.
        raise SystemExit('BV-002A audit failed; operator should verify the read-only service and schema.') from None
    finally:
        if connection is not None:
            connection.close()


if __name__ == '__main__':
    main()
