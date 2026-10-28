"""Full provider HTTP archive since 2026-10-01, opt-in, resumable.

Examples:
  python manage.py collect_provider_full_archive --provider all --seed --apply
  python manage.py collect_provider_full_archive --provider api_football --run --apply
  python manage.py collect_provider_full_archive --provider bsd_football --run --apply
  python manage.py collect_provider_full_archive --provider all --status

Shared provider quotas, LIVE reserves and the BSD background daily cap remain
authoritative. --max-requests is an additional per-process safety bound;
provider HTTP 429/401/402 still stops automatically.
"""
from datetime import date

from django.core.management.base import BaseCommand, CommandError
from django.db.models import Count, Sum
from django.utils import timezone

from provider_data.archive_models import ProviderArchiveReceipt, ProviderArchiveTask
from provider_data.archive_plan import START_DATE, MIN_HISTORY_DATE, seed
from provider_data.archive_runner import run
from provider_data.models import Provider


class Command(BaseCommand):
    help = "Capture entire API-Football and BSD REST replies, all fields and bytes."

    def add_arguments(self, parser):
        parser.add_argument(
            "--provider", choices=("api_football", "bsd_football", "all"),
            default="all",
        )
        parser.add_argument("--seed", action="store_true")
        parser.add_argument("--run", action="store_true")
        parser.add_argument("--status", action="store_true")
        parser.add_argument("--repair-known-blocks", action="store_true",
                            help="Reconcile obsolete endpoint/cadence tasks; preserve existing receipts.")
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--since", default=START_DATE.isoformat())
        parser.add_argument("--through", default=None)
        parser.add_argument("--max-requests", type=int, default=0)
        parser.add_argument("--request-interval", type=float, default=0.5)
        parser.add_argument("--no-auto-seed", action="store_true",
                            help="Additional workers: consume queue without repeating the primary worker seeding.")

    def handle(self, *args, **options):
        if not any(options[k] for k in ("seed", "run", "status", "repair_known_blocks")):
            raise CommandError("Choose --seed, --run or --status")
        try:
            since = date.fromisoformat(options["since"])
            through = (date.fromisoformat(options["through"])
                       if options["through"] else timezone.now().date())
        except ValueError as exc:
            raise CommandError("Invalid ISO date") from exc
        if since < MIN_HISTORY_DATE or through < since:
            raise CommandError("Historical archiving starts at 2000-01-01")
        if options["max_requests"] < 0:
            raise CommandError("max-requests must be nonnegative")
        if (options["seed"] or options["run"] or options["repair_known_blocks"]) and not options["apply"]:
            self.stdout.write(
                "DRY RUN: no HTTP, no DB writes. Use --apply to seed/run."
            )
            return
        slugs = (("api_football", "bsd_football")
                 if options["provider"] == "all"
                 else (options["provider"],))
        for slug in slugs:
            provider = Provider.objects.filter(slug=slug).first()
            if provider is None:
                if not options["apply"]:
                    raise CommandError(f"Provider {slug} not registered")
                provider = Provider.objects.create(
                    slug=slug, name=slug.replace("_", " ").title(),
                )
            if options["repair_known_blocks"] and slug == "api_football":
                # Invalid endpoint was previously scheduled for every
                # league-season; keep immutable error receipts and skip only
                # not-yet-fetched requests.
                no_referees = ProviderArchiveTask.objects.filter(
                    provider=provider, endpoint="/referees",
                    status__in=("pending", "retry"),
                ).update(status="skipped",
                         last_error="API_FOOTBALL_HAS_NO_REFEREES_ENDPOINT")
                old_fixture_live = ProviderArchiveTask.objects.filter(
                    provider=provider, endpoint="/odds/live",
                    params__has_key="fixture",
                    status__in=("pending", "retry", "done"),
                ).update(status="skipped",
                         last_error="OLD_PER_FIXTURE_LIVE_ODDS_LOOP_REPLACED_BY_GLOBAL")
                live_upgraded = ProviderArchiveTask.objects.filter(
                    provider=provider,
                    endpoint="/fixtures", params__live="all",
                ).update(refresh_seconds=600, priority=0)
                odds_upgraded = ProviderArchiveTask.objects.filter(
                    provider=provider, endpoint="/odds/live",
                    params={},
                ).update(refresh_seconds=600, priority=0)
                old_odds = ProviderArchiveTask.objects.filter(
                    provider=provider, endpoint="/odds",
                    status__in=("done", "pending", "retry"),
                ).update(refresh_seconds=0)
                self.stdout.write(
                    f"{slug}: INVALID_REFEREE_SKIPPED={no_referees} "
                    f"OLD_LIVE_ODDS_SKIPPED={old_fixture_live} "
                    f"LIVE_INTERVAL_600={live_upgraded+odds_upgraded} "
                    f"HIST_ODDS_ONE_SHOT={old_odds}"
                )
            if options["repair_known_blocks"] and slug == "bsd_football":
                ProviderArchiveTask.objects.filter(
                    provider=provider, endpoint="/events/live/",
                ).update(refresh_seconds=600, priority=0)
                global_events = ProviderArchiveTask.objects.filter(
                    provider=provider, endpoint="/events/",
                    status__in=("pending", "retry"),
                    params__has_key="limit",
                ).filter(params__has_key="offset")
                for key in ("date_from", "date_to", "season_id",
                            "league_id", "team_id", "status", "live"):
                    global_events = global_events.exclude(
                        **{"params__has_key": key}
                    )
                no_date = global_events.update(
                    status="skipped",
                    last_error="REPLACED_BY_OCTOBER_FIRST_DATE_FILTERED_EVENT_LIST",
                )
                self.stdout.write(
                    f"{slug}: UNBOUNDED_OLD_EVENT_PAGES_SKIPPED={no_date}"
                )
                updated = ProviderArchiveTask.objects.filter(
                    provider=provider, endpoint="/__openapi__", params={},
                    status="blocked", last_http_status=302,
                ).update(
                    status="pending", not_before=timezone.now(),
                    last_error="",
                )
                self.stdout.write(
                    f"{slug}: REQUEUED_SCHEMA_302={updated}; "
                    "BSD 403 and API application errors remain blocked."
                )
            if options["seed"]:
                added = seed(provider, start=since, end=through)
                self.stdout.write(f"{slug}: ENQUEUED {added}")
            if options["run"]:
                result = run(
                    provider, max_requests=options["max_requests"],
                    pause_seconds=options["request_interval"],
                    auto_seed=not options["no_auto_seed"],
                )
                self.stdout.write(f"{slug}: RUN {result}")
            if options["status"] or options["run"]:
                from provider_data.archive_budget import daily_status
                if slug == slugs[0]:
                    self.stdout.write(f"UTC_DAILY_BUDGET: {daily_status()}")
                states = list(
                    ProviderArchiveTask.objects.filter(provider=provider)
                    .values("status").annotate(n=Count("id"))
                    .order_by("status")
                )
                stored = ProviderArchiveReceipt.objects.filter(
                    provider=provider,
                ).aggregate(
                    rows=Count("id"), raw_bytes=Sum("raw_body_size"),
                )
                self.stdout.write(
                    f"{slug}: STATUS tasks={states} archive={stored}"
                )
