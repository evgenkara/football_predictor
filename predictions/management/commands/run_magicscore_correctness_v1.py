"""Read-only alpha correctness research, no subscriber or product changes."""

import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction

from predictions.services.model_arena.correctness_v1 import run


class Command(BaseCommand):
    help = "Train and test frozen Correctness v1 research on causal 1X2 observations"

    def add_arguments(self, parser):
        parser.add_argument("--output-dir", default="artifacts/model_lab/correctness_v1")

    def handle(self, *args, **options):
        if connection.vendor != "postgresql":
            raise CommandError("PostgreSQL required for read-only transaction")
        try:
            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                    cursor.execute("SET LOCAL statement_timeout = '90000ms'")
                result = run(output_dir=Path(options["output_dir"]))
        except (ValueError, AssertionError) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(json.dumps(result, indent=2, ensure_ascii=False))
        self.stdout.write("DB READ ONLY / PROVIDER CALLS NONE / TELEGRAM NONE")
