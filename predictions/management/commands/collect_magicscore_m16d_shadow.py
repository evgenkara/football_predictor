from datetime import (
    datetime,
    timezone,
)
from pathlib import Path
from time import perf_counter

from django.core.management.base import (
    BaseCommand,
    CommandError,
)

from predictions.models import (
    ApiFootballOddsSnapshot,
)

from predictions.services.model_arena.m16d_shadow import (
    CANDIDATES_FILE,
    ROOT,
    append_jsonl,
    checked_candidates,
    extract_future_markets,
    load_models,
    prospective_rows,
    read_jsonl,
)


class Command(BaseCommand):
    help = (
        "Collect immutable prospective "
        "M16D goal-distribution scores."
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
        started = perf_counter()

        now = datetime.now(
            timezone.utc
        )

        root = Path(
            options["root"]
        ).expanduser().resolve()

        (
            freeze,
            digest,
            model,
            m2b,
        ) = load_models(
            root
        )

        if (
            now
            <= datetime.fromisoformat(
                freeze["frozen_at"]
            )
        ):
            raise CommandError(
                "Scoring time must be "
                "after M16D freeze"
            )

        candidates_path = (
            root / CANDIDATES_FILE
        )

        candidates_path.touch(
            exist_ok=True
        )

        existing_rows = (
            read_jsonl(
                candidates_path
            )
        )

        existing = (
            checked_candidates(
                existing_rows,
                digest,
                freeze["frozen_at"],
            )
        )

        snapshots = (
            ApiFootballOddsSnapshot
            .objects
            .select_related(
                "match"
            )
            .filter(
                snapshot_label="T24",
                kickoff__gt=now,
            )
            .order_by(
                "kickoff",
                "match_id",
                "captured_at",
                "id",
            )
        )

        markets, reasons = (
            extract_future_markets(
                snapshots,
                now,
            )
        )

        (
            new_rows,
            history_n,
            target_n,
        ) = prospective_rows(
            markets,
            existing,
            freeze,
            digest,
            model,
            m2b,
            now,
        )

        append_jsonl(
            candidates_path,
            new_rows,
        )

        all_rows = (
            existing_rows
            + new_rows
        )

        checked_candidates(
            all_rows,
            digest,
            freeze["frozen_at"],
        )

        self.stdout.write(
            "MAGICSCORE M16D "
            "PROSPECTIVE COLLECT"
        )

        self.stdout.write(
            f"Freeze: "
            f"{freeze['frozen_at']} "
            f"{digest}"
        )

        self.stdout.write(
            f"Snapshots scanned: "
            f"{reasons.get('snapshots_scanned', 0)}"
        )

        self.stdout.write(
            f"Complete 3-line markets: "
            f"{reasons.get('complete_matches', 0)}"
        )

        self.stdout.write(
            f"New candidates: "
            f"{len(new_rows)}"
        )

        self.stdout.write(
            f"Already frozen: "
            f"{len(existing)}"
        )

        self.stdout.write(
            f"Finished history replay: "
            f"{history_n}"
        )

        self.stdout.write(
            f"Future target features: "
            f"{target_n}"
        )

        self.stdout.write(
            f"Reasons: {reasons}"
        )

        self.stdout.write(
            f"Runtime: "
            f"{perf_counter() - started:.2f}s"
        )
