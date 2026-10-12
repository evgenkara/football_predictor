"""Freeze a read-only, provenance-audited research cohort. Never calls providers."""
import json
from pathlib import Path
import subprocess
from datetime import datetime, timezone

from django.core.management.base import BaseCommand, CommandError
from football.research.cohort import build, dt, digest
from football.research.source import extract


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument('--decision-after', help='Inclusive actual decision timestamp')
        parser.add_argument('--decision-before', help='Exclusive actual decision timestamp')
        parser.add_argument('--era', choices=['PRE_A5', 'POST_A5', 'UNOBSERVED', 'INVALID_DECISION'])
        parser.add_argument('--as-of', help='Aware ISO cutoff; defaults to current UTC')
        parser.add_argument('--start', help='Inclusive kickoff lower bound; default earliest snapshot UTC date')
        parser.add_argument('--output', help='New directory for JSON source, rows, cohort and manifest')
        parser.add_argument('--source', help='Replay a frozen source.json without database access')
        parser.add_argument('--report-only', action='store_true', help='Print manifest without writing artifacts')

    def handle(self, *args, **options):
        try:
            if not options['report_only'] and not options['output']:
                raise ValueError('--output or --report-only required')
            if options['source']:
                if options['as_of'] or options['start']:
                    raise ValueError('Replay uses the frozen source timestamps; do not override them')
                source = json.loads(Path(options['source']).read_text())
            else:
                as_of = dt(options['as_of']) if options['as_of'] else datetime.now(timezone.utc)
                source = extract(as_of,dt(options['start']) if options['start'] else None)
            rows, manifest = build(source, options['decision_after'], options['decision_before'], options['era'])
            root = Path(__file__).resolve().parents[3]
            commit = subprocess.check_output(['git','rev-parse','HEAD'],cwd=root,text=True).strip()
            tracked_dirty = bool(subprocess.check_output(['git','status','--porcelain','--untracked-files=normal'],cwd=root,text=True).strip())
            files = sorted((root/'football'/'research').glob('*.py'))+[Path(__file__).resolve()]
            manifest.update(generated_at=datetime.now(timezone.utc).isoformat(),git_commit=commit,
                            working_tree_dirty=tracked_dirty,
                            builder_sha256=digest({str(p.relative_to(root)):p.read_text() for p in files}),
                            decision='NOT_ASSESSED: review frozen measurements against docs/value/bv002b_research_cohort_protocol.md')
            if not options['report_only']:
                out = Path(options['output'])
                out.mkdir(parents=True,exist_ok=False)  # Never overwrite a frozen cohort.
                source_artifact = ('source_reference', dict(path=str(Path(options['source']).resolve()), sha256=manifest['source_sha256'])) if options['source'] else ('source', source)
                for name, value in [source_artifact,('rows',rows),('cohort',[r for r in rows if r['reason']=='INCLUDED']),('manifest',manifest)]:
                    (out/f'{name}.json').write_text(json.dumps(value,sort_keys=True,indent=2,allow_nan=False)+'\n')
            self.stdout.write(json.dumps(manifest,sort_keys=True,indent=2))
        except (ValueError, TypeError, KeyError, OSError) as exc:
            raise CommandError(str(exc)) from exc
