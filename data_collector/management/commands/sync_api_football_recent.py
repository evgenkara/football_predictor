from datetime import (
    datetime,
    timedelta,
    timezone as dt_timezone,
)
from collections import Counter
import json
from pathlib import Path
import time

from data_collector.api_football.quota import QuotaPaused

from django.core.management.base import (
    BaseCommand,
    CommandError,
)

from django.db import transaction
from django.utils import timezone

from data_collector.api_football.global_collector import (
    GlobalApiFootballCollector,
    FINISHED_STATUSES,
    HistoricalBackfillPaused,
)
from football.models import (
    ExternalMatchId,
    ExternalTeamId,
    ExternalTournamentId,
    Match,
)


class Command(BaseCommand):

    help = (
        "Discover recent global fixtures and "
        "download details for finished matches."
    )

    def add_arguments(
        self,
        parser,
    ):

        parser.add_argument(
            "--days-back",
            type=int,
            default=2,
        )

        parser.add_argument(
            "--days-forward",
            type=int,
            default=2,
        )

        parser.add_argument(
            "--start-offset",
            type=int,
            help=(
                "Start at this UTC day offset instead of --days-back. "
                "Useful for a bounded prospective probe."
            ),
        )

        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Fetch and classify discovery rows without database writes.",
        )

        parser.add_argument(
            "--summary-only",
            action="store_true",
            help="Omit the per-competition map from dry-run JSON output.",
        )

        parser.add_argument(
            "--priority-order",
            action="store_true",
            help=(
                "Process existing fixture identities first, followed by "
                "mapped teams with empty schedules, represented competitions, "
                "other mapped teams, and finally new provider identities."
            ),
        )

        parser.add_argument(
            "--max-new-fixtures",
            type=int,
            help=(
                "Maximum new fixture identities to create in this run. "
                "Existing identities in requested dates may still be refreshed."
            ),
        )

        parser.add_argument(
            "--max-runtime-seconds",
            type=int,
            default=0,
            help="Stop before starting another date after this runtime (0 disables).",
        )

        parser.add_argument(
            "--min-available-memory-mb",
            type=int,
            default=1024,
            help="Abort before a request/write batch if MemAvailable is lower.",
        )

        parser.add_argument(
            "--max-requests",
            type=int,
            default=400,
        )

        parser.add_argument(
            "--request-interval",
            type=float,
            default=0.25,
        )

    def handle(
        self,
        *args,
        **options,
    ):

        if options["days_back"] < 0 or options["days_forward"] < 0:
            raise CommandError("day windows must be non-negative")
        if options["max_new_fixtures"] is not None and options["max_new_fixtures"] < 1:
            raise CommandError("--max-new-fixtures must be positive")
        if options["max_runtime_seconds"] < 0:
            raise CommandError("--max-runtime-seconds must be non-negative")
        if options["min_available_memory_mb"] < 0:
            raise CommandError("--min-available-memory-mb must be non-negative")
        start_delta = (
            options["start_offset"]
            if options["start_offset"] is not None
            else -options["days_back"]
        )
        if start_delta > options["days_forward"]:
            raise CommandError("--start-offset cannot exceed --days-forward")

        today = datetime.now(
            dt_timezone.utc
        ).date()

        collector = (
            GlobalApiFootballCollector(
                cursor=None,
                max_requests=(
                    options[
                        "max_requests"
                    ]
                ),
                request_interval=(
                    options[
                        "request_interval"
                    ]
                ),
                daily_reserve=500,
                logger=self.stdout.write,
            )
        )

        discovered = 0
        detailed = 0
        dry_run_rows = 0
        dry_run_existing = 0
        dry_run_statuses = Counter()
        dry_run_competitions = Counter()
        batch_provider_rows = 0
        batch_selected_rows = 0
        batch_skipped_new = 0
        batch_priorities = Counter()
        selected_external_ids = []
        new_selected = 0
        run_started = time.monotonic()
        fixed_as_of = timezone.now()
        future_team_ids_before = self._future_team_ids(fixed_as_of)

        try:

            for delta in range(
                start_delta,
                options["days_forward"] + 1,
            ):

                if self._runtime_exceeded(options, run_started):
                    break
                self._require_memory(options)

                if (
                    options["max_new_fixtures"] is not None
                    and new_selected >= options["max_new_fixtures"]
                ):
                    break

                if not collector.quota_available():
                    break

                day = (
                    today
                    + timedelta(
                        days=delta
                    )
                )

                self.stdout.write("")
                self.stdout.write(
                    f"RECENT {day}"
                )

                data = (
                    collector._request(
                        "fixtures",
                        {
                            "date":
                                day.isoformat(),

                            "timezone":
                                "UTC",
                        },
                        use_cache=False,
                    )
                )

                rows = (
                    data.get("response")
                    or []
                )
                batch_provider_rows += len(rows)

                if options["dry_run"]:
                    fixture_ids = []
                    for row in rows:
                        fixture = row.get("fixture") or {}
                        fixture_id = fixture.get("id")
                        if fixture_id is not None:
                            fixture_ids.append(str(fixture_id))
                        short = (fixture.get("status") or {}).get("short") or ""
                        dry_run_statuses[short] += 1
                        league = row.get("league") or {}
                        league_key = f"{league.get('id')}:{league.get('name') or ''}"
                        dry_run_competitions[league_key] += 1

                    dry_run_rows += len(rows)
                    dry_run_existing += ExternalMatchId.objects.filter(
                        provider="api_football",
                        external_id__in=fixture_ids,
                    ).count()
                    continue

                if options["priority_order"] or options["max_new_fixtures"] is not None:
                    remaining = None
                    if options["max_new_fixtures"] is not None:
                        remaining = options["max_new_fixtures"] - new_selected
                    rows, priority_counts, skipped_new = self._prioritize_rows(
                        rows,
                        now=fixed_as_of,
                        new_limit=remaining,
                    )
                    batch_priorities.update(priority_counts)
                    batch_skipped_new += skipped_new
                    new_selected += sum(
                        count for key, count in priority_counts.items()
                        if key != "existing_fixture"
                    )

                batch_selected_rows += len(rows)
                selected_external_ids.extend(
                    str((row.get("fixture") or {}).get("id")) for row in rows
                )
                self._require_memory(options)

                finished_ids = []

                with transaction.atomic():

                    for row in rows:

                        fixture_id = (
                            collector
                            ._upsert_fixture(
                                row
                            )
                        )

                        discovered += 1

                        short_status = (
                            row.get(
                                "fixture",
                                {}
                            )
                            .get(
                                "status",
                                {}
                            )
                            .get("short")
                        )

                        if (
                            short_status
                            in FINISHED_STATUSES
                        ):
                            finished_ids.append(
                                fixture_id
                            )

                pending = (
                    collector
                    ._pending_fixture_ids(
                        finished_ids
                    )
                )

                for offset in range(
                    0,
                    len(pending),
                    collector.BATCH_SIZE,
                ):

                    if not collector.quota_available():
                        break

                    batch = pending[
                        offset:
                        offset
                        + collector.BATCH_SIZE
                    ]

                    detail = (
                        collector._request(
                            "fixtures",
                            {
                                "ids":
                                    "-".join(
                                        batch
                                    )
                            },
                            use_cache=False,
                        )
                    )

                    detailed += (
                        collector
                        ._store_detail_batch(
                            requested_ids=batch,
                            data=detail,
                        )
                    )

        except (HistoricalBackfillPaused, QuotaPaused):

            # The retry-level guard can stop between
            # attempts after fresh quota headers arrive.
            # This is an expected, restartable pause.
            pass

        finally:

            requests = (
                collector.client
                .request_count
            )

            remaining = getattr(
                collector.client,
                "daily_remaining",
                None,
            )

            collector.client.close()

        self.stdout.write("")
        self.stdout.write(
            "=" * 100
        )

        self.stdout.write(
            "RECENT SYNC RESULT"
        )

        self.stdout.write(
            "=" * 100
        )

        self.stdout.write(
            f"Discovered/upserted: {discovered}"
        )

        self.stdout.write(
            f"Detailed saved:      {detailed}"
        )

        self.stdout.write(
            f"Requests:            {requests}"
        )

        self.stdout.write(
            f"Daily remaining:     {remaining}"
        )

        if not options["dry_run"] and selected_external_ids:
            linked_ids = set(
                ExternalMatchId.objects.filter(
                    provider="api_football",
                    external_id__in=selected_external_ids,
                ).values_list("external_id", flat=True)
            )
            expected_ids = set(selected_external_ids)
            if linked_ids != expected_ids:
                missing = sorted(expected_ids - linked_ids)
                raise RuntimeError(
                    "Post-batch fixture identity reconciliation failed: "
                    + ", ".join(missing[:20])
                )

            future_team_ids_after = self._future_team_ids(fixed_as_of)
            batch_result = {
                "as_of": fixed_as_of.isoformat(),
                "provider_rows": batch_provider_rows,
                "selected_rows": batch_selected_rows,
                "skipped_new_candidates": batch_skipped_new,
                "created_fixtures": collector.matches_created,
                "refreshed_fixtures": collector.matches_existing,
                "teams_gaining_future_schedule": len(
                    future_team_ids_after - future_team_ids_before
                ),
                "priority_counts": dict(sorted(batch_priorities.items())),
                "requests": requests,
                "reconciled_fixture_ids": len(linked_ids),
                "elapsed_seconds": round(time.monotonic() - run_started, 3),
            }
            self.stdout.write(
                "BATCH_RESULT " + json.dumps(batch_result, sort_keys=True)
            )

        if options["dry_run"]:
            dry_run_result = {
                "provider_rows": dry_run_rows,
                "existing_fixture_ids": dry_run_existing,
                "new_fixture_candidates": dry_run_rows - dry_run_existing,
                "statuses": dict(sorted(dry_run_statuses.items())),
                "competition_count": len(dry_run_competitions),
                "requests": requests,
                "database_writes": 0,
            }
            if not options["summary_only"]:
                dry_run_result["competitions"] = dict(
                    sorted(dry_run_competitions.items())
                )
            self.stdout.write(
                "DRY_RUN_RESULT "
                + json.dumps(
                    dry_run_result,
                    sort_keys=True,
                )
            )

    @staticmethod
    def _future_team_ids(now):
        home = Match.objects.filter(start_timestamp__gt=now).values_list(
            "home_team_id", flat=True
        ).order_by()
        away = Match.objects.filter(start_timestamp__gt=now).values_list(
            "away_team_id", flat=True
        ).order_by()
        team_ids = set(home)
        team_ids.update(away)
        return team_ids

    @staticmethod
    def _runtime_exceeded(options, started):
        limit = options["max_runtime_seconds"]
        return bool(limit and time.monotonic() - started >= limit)

    @staticmethod
    def _require_memory(options):
        minimum = options["min_available_memory_mb"]
        if not minimum:
            return
        meminfo = Path("/proc/meminfo").read_text(encoding="ascii")
        available_kb = next(
            int(line.split()[1])
            for line in meminfo.splitlines()
            if line.startswith("MemAvailable:")
        )
        if available_kb < minimum * 1024:
            raise CommandError(
                f"resource pressure: MemAvailable {available_kb // 1024} MiB "
                f"is below {minimum} MiB"
            )

    @staticmethod
    def _prioritize_rows(rows, *, now, new_limit):
        fixture_ids = {
            str((row.get("fixture") or {}).get("id")) for row in rows
        }
        existing_fixture_ids = set(
            ExternalMatchId.objects.filter(
                provider="api_football", external_id__in=fixture_ids
            ).values_list("external_id", flat=True)
        )
        team_ids = {
            str(team.get("id"))
            for row in rows
            for team in (row.get("teams") or {}).values()
            if team and team.get("id") is not None
        }
        team_links = dict(
            ExternalTeamId.objects.filter(
                provider="api_football", external_id__in=team_ids
            ).values_list("external_id", "team_id")
        )
        linked_team_ids = set(team_links.values())
        teams_with_future = set(
            Match.objects.filter(
                start_timestamp__gt=now,
                home_team_id__in=linked_team_ids,
            ).values_list("home_team_id", flat=True)
        )
        teams_with_future.update(
            Match.objects.filter(
                start_timestamp__gt=now,
                away_team_id__in=linked_team_ids,
            ).values_list("away_team_id", flat=True)
        )
        competition_ids = {
            str((row.get("league") or {}).get("id")) for row in rows
        }
        represented_competitions = set(
            ExternalTournamentId.objects.filter(
                provider="api_football", external_id__in=competition_ids
            ).values_list("external_id", flat=True)
        )

        def classify(row):
            fixture_id = str((row.get("fixture") or {}).get("id"))
            if fixture_id in existing_fixture_ids:
                return 0, "existing_fixture"
            provider_team_ids = [
                str(team.get("id"))
                for team in (row.get("teams") or {}).values()
                if team and team.get("id") is not None
            ]
            canonical_team_ids = {
                team_links[external_id]
                for external_id in provider_team_ids
                if external_id in team_links
            }
            if canonical_team_ids - teams_with_future:
                return 1, "empty_schedule_team"
            league_id = str((row.get("league") or {}).get("id"))
            if league_id in represented_competitions:
                return 2, "represented_competition"
            if canonical_team_ids:
                return 3, "mapped_team"
            return 4, "new_identity"

        ranked = []
        for row in rows:
            rank, label = classify(row)
            fixture_id = str((row.get("fixture") or {}).get("id"))
            ranked.append((rank, fixture_id, label, row))
        ranked.sort(key=lambda item: (item[0], item[1]))

        selected = []
        counts = Counter()
        selected_new = 0
        skipped_new = 0
        for rank, _fixture_id, label, row in ranked:
            if rank and new_limit is not None and selected_new >= new_limit:
                skipped_new += 1
                continue
            selected.append(row)
            counts[label] += 1
            if rank:
                selected_new += 1
        return selected, counts, skipped_new
