from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter

from django.core.management.base import BaseCommand, CommandError

from predictions.services.model_arena.cross_market_portfolio_v2 import (
    CANDIDATES,
    CANDIDATE_ROOT,
    DAYS,
    LIVE,
    M10_ROOT,
    M13_ROOT,
    M15_ROOT,
    ROOT,
    SELECTIONS,
    check_observed,
    finalize,
    load_freeze,
    observe,
    read_jsonl,
    source_rows,
)


class Command(BaseCommand):
    help = (
        "Collect prospective 1X2 + BTTS + DC "
        "cross-market portfolio v2."
    )

    def add_arguments(self, parser):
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

        root = (
            Path(
                options["root"]
            )
            .expanduser()
            .resolve()
        )

        (
            freeze,
            digest,
            sources,
        ) = load_freeze(
            root
        )

        if now <= datetime.fromisoformat(
            freeze["created_at"]
        ):
            raise CommandError(
                "Portfolio v2 collector ran before freeze"
            )

        for filename in (
            CANDIDATES,
            SELECTIONS,
            DAYS,
        ):
            (
                root
                / filename
            ).touch(
                exist_ok=True
            )

        existing = read_jsonl(
            root
            / CANDIDATES
        )

        check_observed(
            existing,
            freeze,
            digest,
        )

        m10 = read_jsonl(
            M10_ROOT
            / "prospective_shadow.jsonl"
        )

        m13 = read_jsonl(
            M13_ROOT
            / "prospective_candidates.jsonl"
        )

        m15 = read_jsonl(
            M15_ROOT
            / "m15_prospective_candidates.jsonl"
        )

        numbers = {
            0: "H",
            1: "D",
            2: "A",
        }

        settled = {
            (
                "1X2",
                int(
                    row["match_id"]
                ),
                numbers[
                    int(
                        row["outcome"]
                    )
                ],
            )
            for row in read_jsonl(
                CANDIDATE_ROOT
                / "settlements.jsonl"
            )
        }

        settled.update({
            (
                "BTTS",
                int(
                    row["match_id"]
                ),
                row["outcome"],
            )
            for row in read_jsonl(
                M13_ROOT
                / "prospective_settlements.jsonl"
            )
        })

        settled.update({
            (
                "DOUBLE_CHANCE",
                int(
                    row["match_id"]
                ),
                row["outcome"],
            )
            for row in read_jsonl(
                M15_ROOT
                / "m15_prospective_settlements.jsonl"
            )
        })

        eligible, reasons = source_rows(
            m10,
            m13,
            m15,
            sources,
            freeze,
            now,
            settled,
        )

        (
            all_rows,
            new,
        ) = observe(
            root,
            existing,
            eligible,
            freeze,
            digest,
            now,
        )

        (
            live,
            new_days,
            days,
            selections,
        ) = finalize(
            root,
            all_rows,
            freeze,
            digest,
            now,
        )

        counts = Counter(
            row["market"]
            for row in new
        )

        self.stdout.write(
            "MAGICSCORE CROSS-MARKET PORTFOLIO v2 COLLECTOR"
        )

        self.stdout.write(
            f"Freeze {freeze['created_at']} ({digest})"
        )

        self.stdout.write(
            "Source rows "
            f"M10R={len(m10)} "
            f"M13U={len(m13)} "
            f"M15={len(m15)}"
        )

        self.stdout.write(
            "New observed "
            f"1X2={counts['1X2']} "
            f"BTTS={counts['BTTS']} "
            f"DC={counts['DOUBLE_CHANCE']} "
            f"total={len(new)}"
        )

        self.stdout.write(
            f"Total observed={len(all_rows)} "
            f"reasons={reasons}"
        )

        for arm, item in (
            live["arms"].items()
        ):
            self.stdout.write(
                f"LIVE {arm}: "
                f"1X2={item['eligible_1x2_matches']} "
                f"BTTS={item['eligible_btts_matches']} "
                f"DC={item['eligible_dc_matches']} "
                f"union={item['union_matches']}"
            )

            self.stdout.write(
                "  "
                + " ".join(
                    f"{policy}="
                    f"{item['policies'][policy]['n']}"
                    for policy in (
                        "TOP1",
                        "TOP3",
                        "TOP5",
                        "TOP10",
                        "TOP20",
                        "P60",
                        "P65",
                    )
                )
            )

        self.stdout.write(
            f"New finalized days={new_days}; "
            f"total days={len(days)} "
            f"selection rows={len(selections)}"
        )

        self.stdout.write(
            f"Runtime {perf_counter()-started:.2f}s"
        )
