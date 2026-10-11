from __future__ import annotations

from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db.models import Max
from django.utils import timezone

from data_collector.api_football.global_collector import (
    GlobalApiFootballCollector,
    HistoricalBackfillPaused,
)
from data_collector.api_football.quota import QuotaPaused
from football.models import (
    ExternalMatchId,
    ExternalProvider,
    RawMatchData,
)


FINAL_STATUSES = {
    "finished",
    "postponed",
    "cancelled",
    "canceled",
    "awarded",
    "abandoned",
}


class Command(BaseCommand):
    help = (
        "Quota-aware API-Football live/upcoming sync "
        "for Magicscore Match Center. "
        "Preview by default; --commit performs API calls."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--commit",
            action="store_true",
        )

        parser.add_argument(
            "--match-id",
            action="append",
            type=int,
            default=[],
            help=(
                "Force-refresh an explicit canonical Match ID. "
                "May be supplied multiple times."
            ),
        )

        parser.add_argument(
            "--past-minutes",
            type=int,
            default=240,
        )

        parser.add_argument(
            "--future-minutes",
            type=int,
            default=90,
        )

        parser.add_argument(
            "--max-fixtures",
            type=int,
            default=60,
        )

        parser.add_argument(
            "--max-requests",
            type=int,
            default=40,
        )

        parser.add_argument(
            "--request-interval",
            type=float,
            default=0.25,
        )

        parser.add_argument(
            "--daily-reserve",
            type=int,
            default=1200,
        )

        parser.add_argument(
            "--live-interval-seconds",
            type=int,
            default=90,
        )

        parser.add_argument(
            "--overdue-interval-seconds",
            type=int,
            default=120,
        )

        parser.add_argument(
            "--upcoming-interval-seconds",
            type=int,
            default=900,
        )

        parser.add_argument(
            "--live-all",
            action="store_true",
        )

    def handle(self, *args, **options):
        now = timezone.now()

        explicit_ids = list(
            dict.fromkeys(
                options["match_id"]
            )
        )

        links = (
            ExternalMatchId.objects
            .filter(
                provider=ExternalProvider.API_FOOTBALL,
            )
            .select_related(
                "match",
                "match__home_team",
                "match__away_team",
                "match__tournament",
            )
        )

        if explicit_ids:
            links = links.filter(
                match_id__in=explicit_ids,
            )
        else:
            start = now - timedelta(
                minutes=options["past_minutes"]
            )

            end = now + timedelta(
                minutes=options["future_minutes"]
            )

            links = (
                links
                .filter(
                    match__start_timestamp__gte=start,
                    match__start_timestamp__lte=end,
                )
                .exclude(
                    match__status__in=FINAL_STATUSES,
                )
            )

        links = list(links)

        if options["live_all"] and options["commit"] and not explicit_ids:
            from data_collector.api_football.live_all_service import run_live_all
            run_live_all(
                links=links, now=now, options=options,
                final_statuses=FINAL_STATUSES, log=self.stdout.write,
            )
            return

        match_ids = [
            link.match_id
            for link in links
        ]

        latest_fixture_fetch = {}

        if match_ids:
            latest_fixture_fetch = dict(
                RawMatchData.objects
                .filter(
                    match_id__in=match_ids,
                    provider="api_football",
                    data_type=RawMatchData.DataType.FIXTURE,
                )
                .values("match_id")
                .annotate(
                    latest=Max("fetched_at")
                )
                .values_list(
                    "match_id",
                    "latest",
                )
            )

        def classification(link):
            match = link.match

            status = (
                match.status
                or ""
            ).strip().lower()

            if explicit_ids:
                return (
                    "manual",
                    0,
                    0,
                )

            if status == "live":
                return (
                    "live",
                    0,
                    options[
                        "live_interval_seconds"
                    ],
                )

            if match.start_timestamp <= now:
                return (
                    "overdue",
                    1,
                    options[
                        "overdue_interval_seconds"
                    ],
                )

            return (
                "upcoming",
                2,
                options[
                    "upcoming_interval_seconds"
                ],
            )

        candidates = []

        skipped_fresh = 0

        counters = {
            "manual": 0,
            "live": 0,
            "overdue": 0,
            "upcoming": 0,
        }

        for link in links:
            match = link.match

            category, priority, interval = (
                classification(link)
            )

            last_fetch = (
                latest_fixture_fetch.get(
                    match.id
                )
            )

            due = explicit_ids or last_fetch is None

            if (
                not due
                and interval > 0
            ):
                age = (
                    now - last_fetch
                ).total_seconds()

                due = age >= interval

            if not due:
                skipped_fresh += 1
                continue

            distance = abs(
                (
                    match.start_timestamp
                    - now
                ).total_seconds()
            )

            candidates.append(
                (
                    priority,
                    distance,
                    match.id,
                    category,
                    last_fetch,
                    link,
                )
            )

            counters[category] += 1

        # LIVE FAIRNESS V1:
        # Preserve category priority, then serve oldest RAW first.
        # Never-fetched matches go first.
        # Prevent recently started matches starving older live games.
        candidates.sort(
            key=lambda item: (
                item[0],
                item[4] is not None,
                item[4].timestamp()
                if item[4] is not None
                else float("-inf"),
                item[1],
                item[2],
            )
        )

        max_fixtures = max(
            1,
            options["max_fixtures"],
        )

        candidates = candidates[
            :max_fixtures
        ]

        mode = (
            "COMMIT"
            if options["commit"]
            else "PREVIEW"
        )

        self.stdout.write(
            f"mode: {mode}"
        )

        self.stdout.write(
            f"as_of: {now.isoformat()}"
        )

        self.stdout.write(
            f"window_candidates: {len(links)}"
        )

        self.stdout.write(
            f"due: {len(candidates)}"
        )

        self.stdout.write(
            f"skipped_fresh: {skipped_fresh}"
        )

        self.stdout.write(
            (
                "due_by_class: "
                f"live={counters['live']} "
                f"overdue={counters['overdue']} "
                f"upcoming={counters['upcoming']} "
                f"manual={counters['manual']}"
            )
        )

        for (
            _priority,
            _distance,
            _match_id,
            category,
            last_fetch,
            link,
        ) in candidates:
            match = link.match

            self.stdout.write(
                (
                    f"[{category}] "
                    f"match={match.id} "
                    f"fixture={link.external_id} "
                    f"status={match.status} "
                    f"kickoff={match.start_timestamp.isoformat()} "
                    f"last={last_fetch.isoformat() if last_fetch else '-'} "
                    f"{match.home_team.name} - "
                    f"{match.away_team.name}"
                )
            )

        if not options["commit"]:
            return

        if not candidates:
            self.stdout.write(
                "Nothing due for refresh."
            )
            return

        collector = GlobalApiFootballCollector(
            cursor=None,
            max_requests=options[
                "max_requests"
            ],
            request_interval=options[
                "request_interval"
            ],
            daily_reserve=options[
                "daily_reserve"
            ],
            logger=self.stdout.write,
        )

        external_ids = [
            str(item[5].external_id)
            for item in candidates
        ]

        saved = 0
        processed = 0
        batches = 0

        try:
            for offset in range(
                0,
                len(external_ids),
                collector.BATCH_SIZE,
            ):
                if not collector.quota_available():
                    self.stdout.write(
                        "Quota guard stopped Match Center sync."
                    )
                    break

                batch = external_ids[
                    offset:
                    offset
                    + collector.BATCH_SIZE
                ]

                self.stdout.write(
                    (
                        "refresh fixtures "
                        f"batch={batches + 1}: "
                        + ",".join(batch)
                    )
                )

                data = collector._request(
                    "fixtures",
                    {
                        "ids": "-".join(batch),
                    },
                    use_cache=False,
                )

                batch_saved = (
                    collector._store_detail_batch(
                        requested_ids=batch,
                        data=data,
                    )
                )

                saved += batch_saved
                processed += len(batch)
                batches += 1

        except (
            HistoricalBackfillPaused,
            QuotaPaused,
        ):
            self.stdout.write(
                "Match Center sync paused by quota guard."
            )

        finally:
            requests = (
                collector.client.request_count
            )

            remaining = getattr(
                collector.client,
                "daily_remaining",
                None,
            )

            collector.client.close()

        self.stdout.write("")
        self.stdout.write(
            "=" * 72
        )

        self.stdout.write(
            "MATCH CENTER SYNC V2 RESULT"
        )

        self.stdout.write(
            "=" * 72
        )

        self.stdout.write(
            f"Due:              {len(candidates)}"
        )

        self.stdout.write(
            f"Processed:        {processed}"
        )

        self.stdout.write(
            f"Detail saved:     {saved}"
        )

        self.stdout.write(
            f"Batches:          {batches}"
        )

        self.stdout.write(
            f"API requests:     {requests}"
        )

        self.stdout.write(
            f"Daily remaining:  {remaining}"
        )
