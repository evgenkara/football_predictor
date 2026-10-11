import json
from django.core.management.base import BaseCommand
from django.db import connection, transaction
from data_collector.services.odds_diagnostics import odds_metrics, audit_odds, read_runs, journal_totals


class Command(BaseCommand):
    help = 'Read-only prospective odds reconciliation; no provider requests.'

    def add_arguments(self, parser):
        parser.add_argument('--audit', action='store_true', help='Inspect raw provenance and distributions.')
        parser.add_argument('--run-log', help='Optional JSONL journal to aggregate observed runs.')

    def handle(self, *args, **options):
        already_in_transaction = connection.in_atomic_block
        with transaction.atomic():
            # PostgreSQL permits SET TRANSACTION only before the transaction's
            # first query.  Respect a caller-owned transaction (notably Django
            # TestCase) instead of trying to change its isolation mid-flight.
            if connection.vendor == 'postgresql' and not already_in_transaction:
                with connection.cursor() as cursor:
                    cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
            result = odds_metrics()
            if options['audit']:
                result['audit'] = audit_odds()
            if options['run_log']:
                result['observed_runs'] = journal_totals(read_runs(options['run_log']))
        self.stdout.write(json.dumps(result, indent=2))
