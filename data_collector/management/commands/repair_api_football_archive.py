"""Plan or explicitly execute bounded repairs of known missing historical blocks."""
import fcntl
import json
import os
from pathlib import Path
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from data_collector.api_football.archive_policy import BUDGETS, CURSOR_KEY
from data_collector.api_football.archive_repair import (
    ArchiveRepairCollector, expected_identities, repair_plan, validate_repair_response,
)
from data_collector.api_football.global_collector import HistoricalBackfillPaused
from data_collector.api_football.quota import QuotaPaused
from data_collector.models import ApiFootballHistoricalCursor


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument('--fixture-ids-file', required=True, type=Path, help='JSON list of 1–200 known fixture IDs')
        parser.add_argument('--execute', action='store_true', help='Without this flag, only inspect known local gaps')
        parser.add_argument('--max-requests', type=int, default=20)

    def handle(self, *args, **options):
        if not 1 <= options['max_requests'] <= BUDGETS['historical_repair']:
            raise CommandError('Repair request cap must be 1–100; shared daily cap also applies')
        try:
            ids = json.loads(options['fixture_ids_file'].read_text())
            cursor = ApiFootballHistoricalCursor.objects.get(key=CURSOR_KEY)
            logs = Path(settings.BASE_DIR)/'logs';logs.mkdir(exist_ok=True)
            with (logs/'api_football_collection.lock').open('a') as lock:
                try:
                    fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError as exc:
                    raise CommandError('Collector busy; retry this bounded repair later') from exc
                plan = repair_plan(cursor,ids)
                self.stdout.write(json.dumps(dict(mode='REPAIR_ONLY',plan=plan,execute=options['execute']),indent=2))
                if not options['execute'] or not plan:
                    return
                expected = expected_identities(plan)
                # Manual execution is still subject to the production ledger and
                # cannot opt into a larger budget or bypass live protection.
                os.environ.update(API_FOOTBALL_QUOTA_LEDGER=str(logs/'api_football_quota.json'),
                                  API_FOOTBALL_QUOTA_CONSUMER='historical_repair',
                                  API_FOOTBALL_QUOTA_BUDGETS=json.dumps(BUDGETS))
                collector = ArchiveRepairCollector(max_requests=options['max_requests'],daily_reserve=500,request_interval=.35)
                evidence = dict(started_at=timezone.now().isoformat(),fixture_ids=[r['fixture_id'] for r in plan],completed_ids=[],stop_reason=None)
                try:
                    for offset in range(0,len(plan),20):
                        batch = [r['fixture_id'] for r in plan[offset:offset+20]]
                        data = collector._request('fixtures',{'ids':'-'.join(batch)},use_cache=False)
                        validate_repair_response(data,{fid:expected[fid] for fid in batch})
                        collector._store_detail_batch(batch,data)
                        evidence['completed_ids'].extend(batch)
                    evidence['stop_reason']='completed'
                except (HistoricalBackfillPaused,QuotaPaused):
                    evidence['stop_reason']='quota_pause; re-plan the same explicit ID file'
                except Exception:
                    evidence['stop_reason']='failed; no cursor advance'
                    raise
                finally:
                    evidence.update(finished_at=timezone.now().isoformat(),requests=collector.client.request_count)
                    with (logs/'api_football_archive_repairs.jsonl').open('a') as stream:
                        stream.write(json.dumps(evidence,sort_keys=True)+'\n')
                    collector.client.close()
                self.stdout.write(json.dumps(evidence,indent=2))
        except (ValueError,OSError,ApiFootballHistoricalCursor.DoesNotExist) as exc:
            raise CommandError(str(exc)) from exc
