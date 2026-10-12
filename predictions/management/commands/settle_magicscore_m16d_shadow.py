from datetime import (
    datetime,
    timezone,
)
from pathlib import Path

from django.core.management.base import (
    BaseCommand,
)

from football.models import Match

from predictions.services.model_arena.m16d_shadow import (
    CANDIDATES_FILE,
    ROOT,
    SETTLEMENTS_FILE,
    append_jsonl,
    checked_candidates,
    load_freeze,
    read_jsonl,
    settle_rows,
)


class Command(BaseCommand):
    help = (
        "Settle finished immutable "
        "M16D prospective observations."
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
        now = datetime.now(
            timezone.utc
        )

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

        checked_candidates(
            candidates,
            digest,
            freeze["frozen_at"],
        )

        settlements_path = (
            root / SETTLEMENTS_FILE
        )

        settlements_path.touch(
            exist_ok=True
        )

        settlements = read_jsonl(
            settlements_path
        )

        match_ids = {
            int(
                row["match_id"]
            )
            for row in candidates
        }

        matches = {
            match.id: match
            for match in (
                Match.objects
                .filter(
                    id__in=match_ids,
                    status="finished",
                    home_score__isnull=False,
                    away_score__isnull=False,
                )
                .only(
                    "id",
                    "start_timestamp",
                    "home_score",
                    "away_score",
                )
            )
        }

        new_rows, reasons = (
            settle_rows(
                candidates,
                settlements,
                matches,
                now,
                digest,
            )
        )

        append_jsonl(
            settlements_path,
            new_rows,
        )

        self.stdout.write(
            "MAGICSCORE M16D "
            "PROSPECTIVE SETTLE"
        )

        self.stdout.write(
            f"Candidates: "
            f"{len(candidates)}"
        )

        self.stdout.write(
            f"New settlements: "
            f"{len(new_rows)}"
        )

        self.stdout.write(
            f"Settled total: "
            f"{len(settlements) + len(new_rows)}"
        )

        self.stdout.write(
            f"Pending/reasons: "
            f"{reasons}"
        )
