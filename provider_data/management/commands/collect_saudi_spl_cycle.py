from collections import defaultdict

from django.core.management import call_command
from django.core.management.base import BaseCommand

from provider_data.models import (
    Provider,
    ProviderRawSnapshot,
)


class Command(BaseCommand):
    help = (
        "Run one production Saudi SPL Foundation cycle: "
        "refresh identities/fixtures, collect only new completed "
        "gameweeks, then repair multi-fixture anomalies."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--sleep",
            type=float,
            default=1.0,
        )

    def handle(self, *args, **opts):
        print("=" * 100)
        print("SAUDI SPL FOUNDATION CYCLE")
        print("=" * 100)

        # ----------------------------------------------------------
        # 1. Refresh bootstrap + full-season fixture feed.
        #    Raw layer remains hash-idempotent.
        # ----------------------------------------------------------

        print()
        print("STEP 1 — BOOTSTRAP + FIXTURES")

        call_command(
            "collect_saudi_spl"
        )

        provider = Provider.objects.get(
            slug="saudi_spl_fantasy"
        )

        fixtures_snapshot = (
            ProviderRawSnapshot.objects
            .filter(
                provider=provider,
                request_key="fixtures",
            )
            .order_by("-fetched_at")
            .first()
        )

        fixtures = (
            fixtures_snapshot.payload
            or []
        )

        by_gw = defaultdict(list)

        for fixture in fixtures:
            gw = fixture.get("event")

            if gw is None:
                continue

            by_gw[int(gw)].append(
                fixture
            )

        completed = {
            gw
            for gw, rows
            in by_gw.items()
            if (
                rows
                and all(
                    f.get("finished") is True
                    for f in rows
                )
            )
        }

        # ----------------------------------------------------------
        # 2. Detect gameweeks for which event/live has never been
        #    stored. We deliberately do NOT refetch completed GWs.
        # ----------------------------------------------------------

        collected = set()

        for snapshot in (
            ProviderRawSnapshot.objects
            .filter(
                provider=provider,
                collector_version=(
                    "saudi_spl_event_live_v1"
                ),
            )
        ):
            gw = (
                snapshot.metadata
                or {}
            ).get("gameweek")

            if gw is None:
                try:
                    gw = int(
                        snapshot.request_key
                        .split(":")[1]
                    )
                except Exception:
                    continue

            collected.add(
                int(gw)
            )

        missing = sorted(
            completed
            - collected
        )

        print()
        print("STEP 2 — COMPLETED GAMEWEEKS")
        print("completed:", sorted(completed))
        print("collected:", sorted(collected))
        print("missing:", missing)

        if missing:
            call_command(
                "collect_saudi_spl_live",
                gameweeks=missing,
                sleep=opts["sleep"],
            )
        else:
            print(
                "No new completed gameweeks."
            )

        # ----------------------------------------------------------
        # 3. Detect all known multi-fixture anomalies.
        #    Router performs HTTP only for unrepaired players.
        # ----------------------------------------------------------

        print()
        print("STEP 3 — MULTI-FIXTURE REPAIR")

        call_command(
            "repair_saudi_spl_multifixture",
            sleep=opts["sleep"],
        )

        print()
        print("=" * 100)
        print(
            "SAUDI SPL CYCLE COMPLETE"
        )
        print("=" * 100)
