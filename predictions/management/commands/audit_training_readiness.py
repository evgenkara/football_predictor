import json

from django.core.management.base import BaseCommand, CommandError
from django.core.serializers.json import DjangoJSONEncoder
from django.db import DatabaseError

from predictions.services.readiness import AuditFailure, TrainingReadinessAudit


class Command(BaseCommand):
    help = "Read-only API-Football training readiness audit (no provider requests)."
    requires_system_checks = []
    requires_migrations_checks = False

    def add_arguments(self, parser):
        parser.add_argument("--json", action="store_true", help="Machine-readable report on stdout")
        parser.add_argument("--by-competition", action="store_true", help="Expand competition-season report to at most 100 rows")
        parser.add_argument("--history-sample", type=int, default=0, help="Optional latest-N history estimate, 0..200 (default disabled)")
        parser.add_argument("--top", type=int, default=20, help="Top competitions, 1..100 (default 20)")

        parser.add_argument("--field-coverage", action="store_true", help="Optional coverage of all 18 normalized field pairs")
        parser.add_argument("--details", action="store_true", help="Optional distinct team/season counts and mapping multiplicity")

    def handle(self, *args, **options):
        def progress(event, name, metadata):
            if options["json"]:
                return
            if event == "start":
                self.stdout.write(f"[{metadata['index']}/{metadata['total']}] {name}...")
            elif event == "query":
                self.stdout.write(f"  Query {metadata['query_number']}: {metadata['query_name']}...")
            elif metadata["status"] == "ok":
                self.stdout.write(f"OK — {metadata['elapsed_seconds']:.2f}s")
            else:
                self.stdout.write(
                    f"{metadata['status'].upper()} — {metadata['classification']}\n"
                    f"Section: {name}\nSQLSTATE: {metadata['sqlstate'] or 'unavailable'}\n"
                    f"Exception: {metadata['exception_class']}\n"
                    f"Query: {metadata.get('query_number', 0)}\nElapsed: {metadata['elapsed_seconds']:.2f}s")
            self.stdout.flush()

        failed = False
        try:
            report = TrainingReadinessAudit(
                by_competition=options["by_competition"], history_sample=options["history_sample"], top=options["top"],
                field_coverage=options["field_coverage"], details=options["details"], progress=progress,
            ).run()
        except AuditFailure as exc:
            report = exc.report
            failed = True
        except ValueError as exc:
            raise CommandError(str(exc)) from None
        except (DatabaseError, TimeoutError):
            # Avoid dumping DB parameters, SQL or exception payloads.
            raise CommandError("Audit stopped: database error or read-only time/lock budget exceeded. No report completed; no data changed. Review database health before retrying.") from None
        if options["json"]:
            self.stdout.write(json.dumps(report, cls=DjangoJSONEncoder, indent=2, sort_keys=True))
        else:
            self.stdout.write(render_human(report))
        if failed:
            raise CommandError("Audit stopped: essential section or non-timeout database failure; completed results are included above. No data changed.") from None


def render_human(report):
    def dump(value):
        return json.dumps(value, cls=DjangoJSONEncoder, ensure_ascii=True, sort_keys=True)

    lines = ["=" * 60, "MAGICSCORE TRAINING DATA READINESS", "=" * 60,
             "Report status: " + report["status"].upper()]
    if "summary" in report:
        summary = report["summary"]
        lines.extend([f"API-Football linked: {summary['linked']:,}",
                      f"Finished scored: {summary['finished_scored']:,}",
                      "Statuses: " + dump(summary["statuses"]),
                      "Other statuses: " + dump(summary["other_statuses"]),
                      "Anomalies: " + dump(summary["anomalies"])])
    if "tiers" in report:
        for tier in ("CORE", "STATS", "XG"):
            lines.append(f"{tier}: {dump(report['tiers'][tier])}")
    for name, title in (("raw", "RAW COVERAGE / NORMALIZATION"),
                        ("yearly", "TIME COVERAGE (UTC)"),
                        ("competitions", "TOP COMPETITIONS"),
                        ("normalized", "NORMALIZED FIELD COVERAGE"),
                        ("details", "ARCHIVE DETAILS"), ("history", "HISTORY DEPTH")):
        if name in report:
            lines.extend(["", title, dump(report[name])])
    if "compatibility" in report:
        compatibility = report["compatibility"]
        lines.extend(["", "ML COMPATIBILITY", "DatasetBuilder: " + compatibility["dataset_builder"],
                      "Temporal leakage: " + compatibility["temporal_leakage"],
                      "Provider neutrality: " + compatibility["provider_neutrality"],
                      dump(compatibility["findings"]),
                      "Canonical aliases: " + dump(compatibility["canonical_aliases"]),
                      "Unsupported SofaScore features: " + dump(compatibility["unsupported_sofascore_features"]),
                      compatibility["coverage_degradation"],
                      "BLOCKERS", dump(compatibility["blockers"]),
                      "RECOMMENDED NEXT STEP", compatibility["recommended_next_step"]])
    lines.extend(["", "SECTIONS", dump(report["sections"]), report["consistency"],
                  "Elapsed seconds: " + dump(report["elapsed_seconds"])])
    return "\n".join(lines)
