from pathlib import Path

from django.core.management.base import (
    BaseCommand,
)

from predictions.services.model_arena.m16d_shadow import (
    CANDIDATES_FILE,
    REPORT_JSON_FILE,
    REPORT_TXT_FILE,
    ROOT,
    SETTLEMENTS_FILE,
    atomic_json,
    build_report,
    load_freeze,
    read_jsonl,
    report_text,
)


class Command(BaseCommand):
    help = (
        "Report M16D prospective shadow "
        "proper-scoring evidence."
    )

    def add_arguments(
        self,
        parser,
    ):
        parser.add_argument(
            "--root",
            default=str(ROOT),
        )

    def handle(
        self,
        *args,
        **options,
    ):
        root = Path(
            options["root"]
        ).expanduser().resolve()

        freeze, digest = (
            load_freeze(
                root
            )
        )

        candidates = read_jsonl(
            root / CANDIDATES_FILE
        )

        settlements = read_jsonl(
            root / SETTLEMENTS_FILE
        )

        report = build_report(
            candidates,
            settlements,
            freeze,
            digest,
        )

        atomic_json(
            root
            / REPORT_JSON_FILE,
            report,
        )

        text = report_text(
            report
        )

        (
            root
            / REPORT_TXT_FILE
        ).write_text(
            text + "\n",
            encoding="utf-8",
        )

        self.stdout.write(
            text
        )
