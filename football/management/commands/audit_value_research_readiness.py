"""Audit local prospective evidence without database writes or provider access."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import tempfile

from django.core.management.base import BaseCommand, CommandError
from football.research.cohort import dt, digest
from football.research.eras import POST_A5_AT
from football.research.readiness import audit
from football.research.source import extract


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument('--as-of', help='Aware UTC evidence cutoff; not a database rewind')
        parser.add_argument('--source', help='Replay frozen source JSON without database access')
        parser.add_argument('--output', default='research/output/readiness/latest.json', help='Compact report, replaced atomically')

    def handle(self, *args, **options):
        try:
            if options['source']:
                if options['as_of']:
                    raise ValueError('Replay uses source cutoff')
                source = json.loads(Path(options['source']).read_text())
            else:
                cutoff = dt(options['as_of']) if options['as_of'] else datetime.now(timezone.utc)
                source = extract(cutoff, observation_start=POST_A5_AT)
            report = audit(source)
            root = Path(__file__).resolve().parents[3]
            files = sorted((root/'football/research').glob('*.py')) + [Path(__file__).resolve()]
            report.update(git_commit=subprocess.check_output(['git','rev-parse','HEAD'],cwd=root,text=True).strip(),
                          working_tree_dirty=bool(subprocess.check_output(['git','status','--porcelain'],cwd=root,text=True).strip()),
                          implementation_sha256=digest({str(p.relative_to(root)):p.read_text() for p in files}))
            out = Path(options['output'])
            if options['source'] and out.resolve() == Path(options['source']).resolve():
                raise ValueError('Output cannot overwrite source')
            out.parent.mkdir(parents=True, exist_ok=True)
            temporary = None
            try:
                with tempfile.NamedTemporaryFile(mode='w', dir=out.parent, delete=False) as f:
                    temporary = f.name
                    json.dump(report, f, sort_keys=True, indent=2, allow_nan=False)
                    f.write('\n')
                os.replace(temporary, out)
                temporary = None
            finally:
                if temporary:
                    os.unlink(temporary)
            self.stdout.write(f"Report: {out}\nPost-A5 candidates: {report['post_a5_candidates']}; mature clean labels: {report['overall']['included']}; completed weeks: {report['time']['completed_weeks']}")
            for level, criteria in report['criteria'].items():
                self.stdout.write(f"{level}: {'YES' if all(c['passed'] for c in criteria) else 'NO'}")
                for c in criteria:
                    if not c['passed']:
                        self.stdout.write(f"  BLOCK {c['name']}: actual={c['actual']}; required={c['required']}")
            self.stdout.write(f"BV-002B2 STATUS: {report['readiness_state']}\nMODEL EXPERIMENTS: {report['model_experiments']}")
        except (ValueError, TypeError, KeyError, OSError) as exc:
            raise CommandError(str(exc)) from exc
