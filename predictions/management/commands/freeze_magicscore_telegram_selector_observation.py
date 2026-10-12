import subprocess

from django.core.management.base import (
    BaseCommand,
)

from predictions.services.telegram_selector_observation import (
    PRODUCT_BASE_COMMIT,
    freeze_observation,
)


def git_rev_parse(value):
    return (
        subprocess.check_output(
            [
                "git",
                "rev-parse",
                value,
            ],
            text=True,
        )
        .strip()
    )


class Command(BaseCommand):
    help = (
        "Freeze Telegram selector "
        "prospective observation v1."
    )

    def handle(self, *args, **options):
        source_commit = git_rev_parse(
            "HEAD"
        )

        product_base = git_rev_parse(
            PRODUCT_BASE_COMMIT
        )

        freeze = freeze_observation(
            source_commit=source_commit,
            product_base_commit=(
                product_base
            ),
        )

        self.stdout.write(
            "MAGICSCORE TELEGRAM "
            "SELECTOR OBSERVATION FREEZE"
        )
        self.stdout.write(
            f"Frozen at: "
            f"{freeze['frozen_at']}"
        )
        self.stdout.write(
            f"Source commit: "
            f"{freeze['source_commit']}"
        )
        self.stdout.write(
            f"Product base: "
            f"{freeze['product_base_commit']}"
        )
        self.stdout.write(
            f"SHA256: "
            f"{freeze['sha256']}"
        )
