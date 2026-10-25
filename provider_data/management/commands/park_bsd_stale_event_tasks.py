"""Park only BSD event tasks with a proven historical native kickoff.

Bounded, reversible queue operation; never deletes tasks, RAW or observations.
Uses the LATEST saved event observation and protects verified contemporary
canonical fixtures. No provider HTTP, migration or identity guessing.
"""
from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from provider_data.archive_models import (
    ProviderArchiveEntityObservation, ProviderArchiveTask,
)
from provider_data.archive_plan import _bsd_event_date
from provider_data.models import Provider, ProviderMatchLink


MARKER = "BSD_PROVEN_OLD_EVENT_PARKED_V1"
DUE = ("pending", "retry")


class Command(BaseCommand):
    help = "Bounded, reversible parking of source-proven stale BSD event tasks; HTTP=0."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--restore", action="store_true")
        parser.add_argument("--after-observation-id", type=int, default=0)
        parser.add_argument("--max-observations", type=int, default=300)
        parser.add_argument("--max-tasks", type=int, default=6000)

    def handle(self, *args, **options):
        cap = options["max_tasks"]
        size = options["max_observations"]
        after = options["after_observation_id"]
        if (not 1 <= size <= 1000 or not 1 <= cap <= 10000
                or after < 0 or (options["restore"] and after)):
            raise CommandError("Invalid bounded parking parameters")
        provider = Provider.objects.filter(slug="bsd_football").first()
        if provider is None:
            raise CommandError("BSD provider not registered")
        if options["restore"]:
            ids = list(
                ProviderArchiveTask.objects.filter(
                    provider=provider, status="skipped", last_error=MARKER,
                ).order_by("pk").values_list("pk", flat=True)[:cap]
            )
            changed = 0
            if options["apply"] and ids:
                changed = ProviderArchiveTask.objects.filter(
                    pk__in=ids, provider=provider,
                    status="skipped", last_error=MARKER,
                ).update(status="pending", last_error="")
            self.stdout.write(
                f"BSD OLD EVENTS RESTORE: selected={len(ids)} restored={changed} "
                f"HTTP=0 RAW_DELETED=0"
            )
            return

        cutoff = timezone.now().date() - timedelta(days=2)
        rows = list(
            ProviderArchiveEntityObservation.objects.filter(
                provider=provider, entity_type="event",
                receipt__endpoint="/events/", receipt__http_status=200,
                pk__gt=after,
            ).order_by("pk").values("pk", "external_id", "data")[:size]
        )
        cursor = rows[-1]["pk"] if rows else after
        possible = set()
        for item in rows:
            native_id = item["external_id"]
            data = item["data"]
            if (not isinstance(data, dict) or not native_id.isdecimal()
                    or int(native_id) <= 0
                    or str(data.get("id") or data.get("event_id") or "") != native_id):
                continue
            kickoff = _bsd_event_date(data)
            if kickoff is not None and kickoff < cutoff:
                possible.add(native_id)

        # An older saved list row cannot override a newer rescheduled match.
        # DISTINCT ON chooses one latest event row per exact native ID.
        latest = (
            ProviderArchiveEntityObservation.objects.filter(
                provider=provider, entity_type="event",
                external_id__in=possible,
            ).order_by("external_id", "-observed_at", "-pk")
            .distinct("external_id")
            .values("external_id", "data")
        )
        stale_ids = set()
        for item in latest:
            data = item["data"]
            native_id = item["external_id"]
            if (not isinstance(data, dict)
                    or str(data.get("id") or data.get("event_id") or "") != native_id):
                continue
            kickoff = _bsd_event_date(data)
            if kickoff is not None and kickoff < cutoff:
                stale_ids.add(native_id)

        if stale_ids:
            protected = set(ProviderMatchLink.objects.filter(
                provider=provider, external_match_id__in=stale_ids,
                is_safe=True, is_verified=True,
                match__start_timestamp__date__gte=cutoff,
            ).values_list("external_match_id", flat=True))
            stale_ids.difference_update(protected)

        ids = list(
            ProviderArchiveTask.objects.filter(
                provider=provider, status__in=DUE, resource_kind="event",
                resource_id__in=stale_ids,
                endpoint__startswith="/events/",
            ).order_by("pk").values_list("pk", flat=True)[:cap + 1]
        ) if stale_ids else []
        if len(ids) > cap:
            # Never move the cursor past rows with unprocessed old tasks.
            raise CommandError(
                f"BSD PARK CAP: more than {cap} eligible tasks; "
                f"after_observation_id={after}; increase --max-tasks "
                "within 10000 or reduce --max-observations"
            )

        changed = 0
        if options["apply"] and ids:
            for offset in range(0, len(ids), 250):
                changed += ProviderArchiveTask.objects.filter(
                    pk__in=ids[offset:offset + 250],
                    provider=provider, status__in=DUE, resource_kind="event",
                ).update(status="skipped", last_error=MARKER)

        self.stdout.write(
            f"BSD OLD EVENTS {'APPLY' if options['apply'] else 'DRY RUN'}: "
            f"observations={len(rows)} proven_old_ids={len(stale_ids)} "
            f"eligible_tasks={len(ids)} parked={changed} "
            f"next_after_observation_id={cursor if options['apply'] else after} "
            f"HTTP=0 RAW_DELETED=0"
        )
