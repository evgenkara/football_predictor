"""Benchmark Recency A on the sealed development period only."""

from django.core.management.base import BaseCommand

from predictions.management.commands.fit_magicscore_v091 import parse_aware_timestamp
from predictions.services.magicscore_v092.recency_aligned_benchmark import run_aligned_development_benchmark


class Command(BaseCommand):
    help = "Compare frozen v0.9.1, original A, and aligned A on development only"

    def add_arguments(self, parser):
        parser.add_argument("--baseline-dir", required=True)
        parser.add_argument("--original-dir", required=True)
        parser.add_argument("--aligned-dir", required=True)
        parser.add_argument("--development-end", required=True)
        parser.add_argument("--output-json", required=True)

    def handle(self, *args, **options):
        report = run_aligned_development_benchmark(
            options["baseline_dir"], options["original_dir"], options["aligned_dir"],
            parse_aware_timestamp(options["development_end"], "--development-end"),
            options["output_json"], self.stdout.write)
        self.stdout.write(self.style.SUCCESS(f"Development gate: {'PASS' if report['gate_pass'] else 'FAIL'}"))
