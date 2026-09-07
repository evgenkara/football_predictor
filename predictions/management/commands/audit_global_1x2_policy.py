from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from predictions.services.global_1x2_baseline import write_report
from predictions.services.high_confidence_policy_audit import audit, console_report


class Command(BaseCommand):
    help = "ML-003C fixed CORE confidence >= 0.75 robustness audit; final test locked"
    requires_system_checks = []
    requires_migrations_checks = False

    def add_arguments(self, parser):
        parser.add_argument("--dataset", required=True)
        for name in ("train-from", "train-to", "validation-from", "validation-to"):
            parser.add_argument(f"--{name}", required=True, help="Inclusive UTC date YYYY-MM-DD")
        parser.add_argument("--output", default="artifacts/ml/ml003c_core_conf075_robustness.json")

    def handle(self, *args, **options):
        output = Path(options["output"])
        try:
            if output.suffix != ".json" or output.exists():
                raise ValueError("Output must be a new .json file; existing reports are not overwritten")
            report = audit(
                options["dataset"], train_from=options["train_from"], train_to=options["train_to"],
                validation_from=options["validation_from"], validation_to=options["validation_to"],
                progress=self.stdout.write,
            )
            write_report(report, output)
        except (ValueError, OSError) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(console_report(report))
        self.stdout.write(f"Report: {output}")
