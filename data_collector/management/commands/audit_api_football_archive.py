"""Read-only local archive closure and raw-block coverage audit."""
import json
from pathlib import Path
from django.core.management.base import BaseCommand, CommandError
from data_collector.services.archive_audit import audit_archive


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument('--output', type=Path)
        parser.add_argument('--deep', action='store_true', help='Also scan raw response availability; no HTTP')
        parser.add_argument('--logs-dir', type=Path, help='Optional retained unattended logs for counter reconciliation')

    def handle(self, *args, **options):
        try:
            report = audit_archive(deep=options['deep'])
            if options['logs_dir']:
                from data_collector.services.archive_log_audit import audit_archive_logs
                evidence = audit_archive_logs(options['logs_dir'])
                report['log_audit'] = {k:v for k,v in evidence.items() if k not in ('days','completed_dates')}
            if options['output']:
                path = options['output']; path.parent.mkdir(parents=True, exist_ok=True)
                temporary = path.with_suffix(path.suffix+'.tmp')
                temporary.write_text(json.dumps(report,sort_keys=True,indent=2)+'\n')
                temporary.replace(path)
            self.stdout.write(json.dumps({k:report[k] for k in ('archive_status','repair_backlog','completion_blockers','budget_mode')},indent=2))
            if report['completion_blockers']:
                raise CommandError('Archive closure not verified; inspect the audit blockers')
        except (ValueError, OSError) as exc:
            raise CommandError(str(exc)) from exc
