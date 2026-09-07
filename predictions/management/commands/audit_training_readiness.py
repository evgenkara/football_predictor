import json

from django.core.management.base import BaseCommand, CommandError
from django.core.serializers.json import DjangoJSONEncoder
from django.db import DatabaseError

from predictions.services.readiness import TrainingReadinessAudit


class Command(BaseCommand):
    help = "Read-only API-Football training readiness audit (no provider requests)."
    requires_system_checks = []
    requires_migrations_checks = False

    def add_arguments(self, parser):
        parser.add_argument("--json", action="store_true", help="Machine-readable report on stdout")
        parser.add_argument("--by-competition", action="store_true", help="Expand competition-season report to at most 100 rows")
        parser.add_argument("--history-sample", type=int, default=0, help="Optional latest-N history estimate, 0..200 (default disabled)")
        parser.add_argument("--top", type=int, default=10, help="Top competitions, 1..100 (default 10)")

    def handle(self, *args, **options):
        try:
            report = TrainingReadinessAudit(
                by_competition=options["by_competition"], history_sample=options["history_sample"], top=options["top"],
            ).run()
        except ValueError as exc:
            raise CommandError(str(exc)) from None
        except (DatabaseError, TimeoutError):
            # Avoid dumping DB parameters, SQL or exception payloads.
            raise CommandError("Audit stopped: database error or read-only time/lock budget exceeded. No report completed; no data changed. Review database health before retrying.") from None
        if options["json"]:
            self.stdout.write(json.dumps(report, cls=DjangoJSONEncoder, indent=2, sort_keys=True))
            return
        self.stdout.write(render_human(report))


def render_human(report):
    def dump(value):
        return json.dumps(value, cls=DjangoJSONEncoder, ensure_ascii=True, sort_keys=True)

    summary = report["summary"]
    lines = ["=" * 60, "MAGICSCORE TRAINING DATA READINESS", "=" * 60,
             f"API-Football linked: {summary['linked']:,}",
             f"Finished scored: {summary['finished_scored']:,}",
             "Statuses: " + dump(summary["statuses"]),
             "Other statuses: " + dump(summary["other_statuses"]),
             "Finished scored details: " + dump(summary["finished_scored_details"]),
             "Anomalies: " + dump(summary["anomalies"]), "Mappings: " + dump(summary["mappings"]),
             "", "TRAINING TIERS (% of finished scored)"]
    for tier in ("CORE", "STATS", "XG"):
        lines.append(f"{tier}: {dump(report['tiers'][tier])}")
    lines.extend(["", "RAW COVERAGE (% of linked)"])
    for field, values in report["raw"]["coverage"].items():
        lines.append(f"{field}: {dump(values)}")
    lines.extend(["", "NORMALIZATION", dump(report["raw"]["normalization"]),
                  "Attempts: " + dump(report["raw"]["attempts"]),
                  "Unknown statuses: " + str(report["raw"]["unknown_normalization_status_count"]),
                  "Error signatures: " + dump(report["raw"]["error_signatures"]),
                  "", "NORMALIZED COVERAGE (% of finished scored; includes absent rows as missing)",
                  "Provider rows all: " + str(report["normalized"]["provider_rows_all"]),
                  "Linked rows: " + str(report["normalized"]["linked_rows"]),
                  "Finished scored rows: " + dump(report["normalized"]["finished_scored_rows"]),
                  "field: home / away / both / partial / missing (counts)"])
    for field, values in report["normalized"]["fields"].items():
        lines.append(f"{field}: " + " / ".join(str(values[k]["count"]) for k in ("home", "away", "both", "partial", "missing"))
                     + f"; both={values['both']['percentage']}%")
    lines.extend(["", "TIME COVERAGE (UTC)"])
    lines.extend(dump(row) for row in report["yearly"])
    lines.extend(["", "TOP COMPETITIONS"])
    lines.extend(dump(row) for row in report["competitions"]["top_tournaments"])
    lines.append("COMPETITION / SEASON READINESS")
    lines.extend(dump(row) for row in report["competitions"]["competition_seasons"])
    lines.append("Competition seasons truncated: " + str(report["competitions"]["seasons_truncated"]))
    lines.extend(["", "HISTORY DEPTH", dump(report["history"]), "", "ML COMPATIBILITY",
                  "DatasetBuilder: " + report["compatibility"]["dataset_builder"],
                  "Temporal leakage: " + report["compatibility"]["temporal_leakage"],
                  "Provider neutrality: " + report["compatibility"]["provider_neutrality"]])
    for finding in report["compatibility"]["findings"]:
        lines.append(f"{finding['status']} [{finding['id']}]: {finding['detail']} ({finding['source']})")
    lines.extend(["Canonical aliases: " + dump(report["compatibility"]["canonical_aliases"]),
                  "Unsupported SofaScore features: " + dump(report["compatibility"]["unsupported_sofascore_features"]),
                  report["compatibility"]["coverage_degradation"], "", "BLOCKERS"])
    lines.extend(f"{i}. {detail}" for i, detail in enumerate(report["compatibility"]["blockers"], 1))
    lines.extend(["", "RECOMMENDED NEXT STEP", report["compatibility"]["recommended_next_step"],
                  report["consistency"], "Elapsed seconds: " + dump(report["elapsed_seconds"])])
    return "\n".join(lines)
