from django.core.management.base import BaseCommand

from predictions.services.dataset import (
    DatasetBuilder,
)


class Command(BaseCommand):

    help = "Build historical pre-match ML dataset"

    def add_arguments(
        self,
        parser,
    ):
        parser.add_argument(
            "--tournament",
            type=int,
            required=True,
        )

        parser.add_argument(
            "--season",
            type=int,
            required=True,
        )

        parser.add_argument(
            "--output",
            type=str,
            required=True,
        )

        parser.add_argument(
            "--min-history",
            type=int,
            default=5,
        )

        parser.add_argument(
            "--limit",
            type=int,
            default=None,
        )

    def handle(
        self,
        *args,
        **options,
    ):
        builder = DatasetBuilder(
            tournament_id=options[
                "tournament"
            ],
            season_id=options[
                "season"
            ],
            min_history=options[
                "min_history"
            ],
        )

        result = builder.export_csv(
            output_path=options[
                "output"
            ],
            limit=options["limit"],
        )

        self.stdout.write("")
        self.stdout.write(
            "=" * 60
        )
        self.stdout.write(
            "DATASET FINISHED"
        )
        self.stdout.write(
            "=" * 60
        )

        self.stdout.write(
            f"Rows:            "
            f"{result['created']}"
        )

        self.stdout.write(
            f"Columns:         "
            f"{result['columns']}"
        )

        self.stdout.write(
            f"Skipped history: "
            f"{result['skipped_history']}"
        )

        self.stdout.write(
            f"Failed:          "
            f"{result['failed']}"
        )

        self.stdout.write(
            f"Output:          "
            f"{result['output']}"
        )
