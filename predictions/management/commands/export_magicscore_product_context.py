from django.core.management.base import BaseCommand

from predictions.services.product_sync import (
    build_product_context_payload,
    write_product_payload,
)


class Command(BaseCommand):
    help = "Export Magicscore product match-analysis context."

    def add_arguments(self, parser):
        parser.add_argument(
            "--output",
            required=True,
        )
        parser.add_argument(
            "--past-days",
            type=int,
            default=3,
        )
        parser.add_argument(
            "--future-days",
            type=int,
            default=14,
        )
        parser.add_argument(
            "--history-days",
            type=int,
            default=365,
        )
        parser.add_argument(
            "--h2h-limit",
            type=int,
            default=5,
        )

    def handle(self, *args, **options):
        payload = build_product_context_payload(
            past_days=options["past_days"],
            future_days=options["future_days"],
            history_days=options["history_days"],
            h2h_limit=options["h2h_limit"],
        )

        write_product_payload(
            payload,
            options["output"],
        )

        self.stdout.write(
            self.style.SUCCESS(
                f"Product context export: {options['output']}"
            )
        )

        for label, section in payload["sections"].items():
            self.stdout.write(
                f"{label}: {len(section['rows'])}"
            )

        context = payload["context"]
        self.stdout.write(
            "Current product teams: "
            f"{context['product_team_count']}"
        )
        self.stdout.write(
            "Current product H2H pairs: "
            f"{context['product_pair_count']}"
        )
        self.stdout.write(
            "365-day team-history matches: "
            f"{context['team_history_match_count']}"
        )
        self.stdout.write(
            "Deep-H2H-only matches: "
            f"{context['deep_h2h_only_match_count']}"
        )
