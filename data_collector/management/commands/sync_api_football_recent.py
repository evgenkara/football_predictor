from datetime import (
    datetime,
    time as datetime_time,
    timedelta,
    timezone as dt_timezone,
)
from collections import Counter
import json
import os
from pathlib import Path
import time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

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
            "--upcoming-local-days",
            type=int,
            default=0,
            help=(
                "Additionally cover every UTC date intersecting this many "
                "complete upcoming calendar days in --calendar-timezone."
            ),
        )

        parser.add_argument(
            "--calendar-timezone",
            default="Europe/Kyiv",
        )
        parser.add_argument(
            "--calendar-only", action="store_true",
            help=(
                "Collect only date-scoped fixtures for the upcoming local "
                "calendar. Do not request finished fixture details."
            ),
        )

        parser.add_argument(
            "--calendar-marker",
            default="logs/api_football_recent_calendar_success.json",
            help="Atomic success marker; written only after complete coverage.",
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
        if options["upcoming_local_days"] < 0:
            raise CommandError("--upcoming-local-days must be non-negative")
        if options["calendar_only"] and not options["upcoming_local_days"]:
            raise CommandError("--calendar-only requires --upcoming-local-days")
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

        fixed_as_of = timezone.now()
        today = fixed_as_of.astimezone(dt_timezone.utc).date()
        required_days = []
        local_window = None
        if options["upcoming_local_days"]:
            try:
                local_window = self._calendar_window(
                    fixed_as_of,
                    options["calendar_timezone"],
                    options["upcoming_local_days"],
                )
            except ZoneInfoNotFoundError as exc:
                raise CommandError(f"unknown calendar timezone: {exc}") from exc
            required_days = local_window["utc_dates"]

        ordinary_days = [
            today + timedelta(days=delta)
            for delta in range(start_delta, options["days_forward"] + 1)
        ]
        # Calendar discovery is the protected purpose of this command.  Run
        # its date calls before supplementary recent/history refreshes so a
        # later detail request can never starve the upcoming calendar.
        days = required_days + [day for day in ordinary_days if day not in required_days]
        if options["calendar_only"]:
            days = required_days  # One request per required UTC date; no extras.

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
        finished_ids = []
        new_selected = 0
        run_started = time.monotonic()
        future_team_ids_before = self._future_team_ids(fixed_as_of)
        successful_days = []
        attempted_required_days = []
        calendar_provider_rows = 0
        stop_reason = None
        failure = None

        try:

            for day in days:

                if self._runtime_exceeded(options, run_started):
                    stop_reason = "runtime_limit"
                    break
                self._require_memory(options)

                if (
                    options["max_new_fixtures"] is not None
                    and new_selected >= options["max_new_fixtures"]
                ):
                    stop_reason = "new_fixture_limit"
                    break

                if not collector.quota_available():
                    stop_reason = "quota_unavailable"
                    break

                self.stdout.write("")
                self.stdout.write(
                    f"RECENT {day}"
                )

                if day in required_days:
                    attempted_required_days.append(day)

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
                successful_days.append(day)
                batch_provider_rows += len(rows)
                if day in required_days:
                    calendar_provider_rows += len(rows)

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

                day_finished_ids = []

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
                            day_finished_ids.append(
                                fixture_id
                            )
                finished_ids.extend(day_finished_ids)

            pending = (
                [] if options["calendar_only"]
                else collector._pending_fixture_ids(finished_ids)
            )
            for offset in range(0, len(pending), collector.BATCH_SIZE):
                if not collector.quota_available():
                    stop_reason = "quota_unavailable"
                    break
                batch = pending[offset:offset + collector.BATCH_SIZE]
                detail = collector._request(
                    "fixtures",
                    {"ids": "-".join(batch)},
                    use_cache=False,
                )
                detailed += collector._store_detail_batch(
                    requested_ids=batch,
                    data=detail,
                )

        except (HistoricalBackfillPaused, QuotaPaused):

            # The retry-level guard can stop between
            # attempts after fresh quota headers arrive.
            # This is an expected, restartable pause.
            stop_reason = "quota_paused"

        except Exception as exc:
            stop_reason = "request_or_write_failed"
            failure = exc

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

        if local_window:
            required_set = set(required_days)
            successful_set = set(successful_days)
            missing_days = sorted(required_set - successful_set)
            complete = (
                not missing_days
                and batch_skipped_new == 0
                and failure is None
                and stop_reason is None
            )
            latest_success = self._read_latest_success(options["calendar_marker"])
            db_total = Match.objects.filter(
                start_timestamp__gte=local_window["start_utc"],
                start_timestamp__lt=local_window["end_utc"],
            ).count()
            if complete and not options["dry_run"]:
                latest_success = timezone.now().isoformat()
                self._write_calendar_marker(
                    options["calendar_marker"],
                    {
                        "version": 1,
                        "timezone": options["calendar_timezone"],
                        "local_start": local_window["local_start"].isoformat(),
                        "local_end": local_window["local_end"].isoformat(),
                        "utc_start": required_days[0].isoformat(),
                        "utc_end": required_days[-1].isoformat(),
                        "successful_date_calls": len(required_days),
                        "local_db_upcoming": db_total,
                        "provider_fixtures": calendar_provider_rows,
                        "created_fixtures": collector.matches_created,
                        "refreshed_fixtures": collector.matches_existing,
                        "completed_at": latest_success,
                    },
                )
            blocks = stop_reason or "none"
            self.stdout.write(
                "RECENT_CALENDAR "
                f"status={'success' if complete else 'not_collected'} "
                f"local={local_window['local_start']}..{local_window['local_end']} "
                f"tz={options['calendar_timezone']} "
                f"utc={required_days[0]}..{required_days[-1]} "
                f"requested={len(set(attempted_required_days))} successful="
                f"{len(required_set & successful_set)} "
                f"provider_fixtures={calendar_provider_rows} "
                f"created={collector.matches_created} "
                f"refreshed={collector.matches_existing} "
                f"db_upcoming_{options['upcoming_local_days']}d={db_total} "
                f"failures={len(missing_days) + int(failure is not None)} "
                f"blocks={blocks} latest_success={latest_success}"
            )
            if not complete:
                missing = ",".join(day.isoformat() for day in missing_days) or "none"
                raise CommandError(
                    "recent calendar was not fully collected; "
                    f"missing_utc_dates={missing}; reason={blocks}"
                )

        if failure is not None:
            raise CommandError(f"recent sync failed: {failure}") from failure

    @staticmethod
    def _calendar_window(now, timezone_name, days):
        zone = ZoneInfo(timezone_name)
        local_start = now.astimezone(zone).date() + timedelta(days=1)
        local_end = local_start + timedelta(days=days - 1)
        start_utc = datetime.combine(
            local_start, datetime_time.min, tzinfo=zone
        ).astimezone(dt_timezone.utc)
        end_utc = datetime.combine(
            local_end + timedelta(days=1), datetime_time.min, tzinfo=zone
        ).astimezone(dt_timezone.utc)
        first_utc_date = start_utc.date()
        last_utc_date = (end_utc - timedelta(microseconds=1)).date()
        utc_dates = [
            first_utc_date + timedelta(days=offset)
            for offset in range((last_utc_date - first_utc_date).days + 1)
        ]
        return {
            "local_start": local_start,
            "local_end": local_end,
            "start_utc": start_utc,
            "end_utc": end_utc,
            "utc_dates": utc_dates,
        }

    @staticmethod
    def _read_latest_success(path):
        try:
            return json.loads(Path(path).read_text(encoding="utf-8"))["completed_at"]
        except (FileNotFoundError, KeyError, TypeError, ValueError, OSError):
            return "none"

    @staticmethod
    def _write_calendar_marker(path, payload):
        marker = Path(path)
        marker.parent.mkdir(parents=True, exist_ok=True)
        temporary = marker.with_name(marker.name + ".tmp")
        with temporary.open("w", encoding="utf-8") as handle:
            json.dump(payload, handle, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        temporary.replace(marker)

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
