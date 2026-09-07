from datetime import date

from django.core.management.base import BaseCommand, CommandError

from predictions.services.global_dataset import GlobalDatasetBuilder


class Command(BaseCommand):
    help = "Export canonical API-Football point-in-time dataset V1 (read-only DB)"
    requires_migrations_checks = False

    def add_arguments(self, parser):
        parser.add_argument("--from", dest="date_from", type=date.fromisoformat)
        parser.add_argument("--to", dest="date_to", type=date.fromisoformat)
        parser.add_argument("--tournament", type=int)
        parser.add_argument("--season", type=int)
        parser.add_argument("--limit", type=int)
        parser.add_argument("--all", action="store_true", dest="all_matches")
        parser.add_argument("--batch-size", type=int, default=500)
        parser.add_argument("--progress-every", type=int, default=10000)
        parser.add_argument("--output", required=True)

    def handle(self, *args, **options):
        self.stdout.write("MAGICSCORE GLOBAL DATASET")
        if options["all_matches"]:
            self.stdout.write(self.style.WARNING("WARNING: --all may process over a million matches and take a long time."))
        self.stdout.write("History warm-up scans earlier canonical CORE matches across competitions; --limit bounds output rows only.")
        try:
            builder = GlobalDatasetBuilder(
                date_from=options["date_from"], date_to=options["date_to"],
                tournament_id=options["tournament"], season_id=options["season"],
                limit=options["limit"], all_matches=options["all_matches"],
                batch_size=options["batch_size"], progress_every=options["progress_every"],
                progress=lambda report: self.stdout.write(
                    f"Processed: {report['matches_processed']} | Targets: {report['targets_scanned']} | Rows: {report['row_count']}"),
            )
            report = builder.export_csv(options["output"])
        except (ValueError, OSError) as exc:
            raise CommandError(str(exc)) from exc
        for label, value in (
            ("Schema", report["schema_version"]), ("Provider", report["provider"]),
            ("Generated at", report["generated_at"]),
            ("Period", f"{report['date_range']['from']} .. {report['date_range']['to']} (inclusive UTC dates)"),
            ("Targets scanned", report["targets_scanned"]), ("Rows emitted", report["row_count"]),
            ("Cold-start rows", report["cold_start_rows"]),
            ("Rows with stats history", report["rows_with_stats_history"]),
            ("Rows with xG history", report["rows_with_xg_history"]),
            ("Columns", report["columns"]), ("Features", report["feature_count"]),
            ("Elapsed", f"{report['elapsed_seconds']}s"),
            ("Output", report["output"]), ("Report", report["report_output"]),
        ):
            self.stdout.write(f"{label}: {value}")
