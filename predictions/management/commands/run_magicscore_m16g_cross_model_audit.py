from pathlib import Path

from django.core.management.base import BaseCommand

from predictions.services.model_arena.m16g_cross_model_audit import (
    OUTPUT_DIR,
    write_report,
)


class Command(BaseCommand):
    help = (
        "Run the retrospective M16G "
        "cross-model universality audit."
    )

    def add_arguments(
        self,
        parser,
    ):
        parser.add_argument(
            "--output-dir",
            default=str(
                OUTPUT_DIR
            ),
        )

    def handle(
        self,
        *args,
        **options,
    ):
        (
            _,
            text,
            json_path,
            txt_path,
        ) = write_report(
            output_dir=Path(
                options[
                    "output_dir"
                ]
            )
        )

        self.stdout.write(
            text
        )

        self.stdout.write(
            f"JSON: {json_path}"
        )

        self.stdout.write(
            f"TXT:  {txt_path}"
        )
