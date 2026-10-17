"""Explicit low-quota Wikidata/Wikipedia enrichment; never a page HTTP call."""
from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from provider_data.product_models import ProviderProductEntity
from web.models import WikimediaPlayerEnrichment
from web.services.native_player_sections import player_profile
from web.services.wikimedia_enrichment import (
    WikimediaBudgetExhausted, WikimediaClient, WikimediaUnavailable, enrich_one,
)


class Command(BaseCommand):
    help = "Enrich verified players from Wikimedia; default DRY_RUN HTTP=0."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--limit", type=int, default=10)
        parser.add_argument("--max-http", type=int, default=60)
        parser.add_argument("--after-pk", type=int, default=0)
        parser.add_argument("--scan-limit", type=int, default=100000)

    def handle(self, *args, **options):
        limit = options["limit"]
        budget = options["max_http"]
        scan = options["scan_limit"]
        after = options["after_pk"]
        if not (1 <= limit <= 100 and 1 <= budget <= 400
                and 1 <= scan <= 100000 and after >= 0):
            raise CommandError("Invalid limits or cursor")
        candidates = (
            ProviderProductEntity.objects.filter(
                provider_slug="api_football", entity_type="player",
                source_endpoint__in=("/players/profiles", "/players"),
                pk__gt=after,
            ).order_by("pk")
            .values_list("pk", "external_id")
        )
        if not options["apply"]:
            self.stdout.write(
                f"WIKIMEDIA DRY_RUN: available_source_rows={candidates.count()} "
                f"limit={limit} http=0 db_writes=0"
            )
            return

        seen = set()
        checked = skipped = matched = unmatched = scanned = 0
        last_pk = after
        cutoff = timezone.now() - timedelta(days=60)
        with WikimediaClient(max_requests=budget) as client:
            for pk, native in candidates.iterator(chunk_size=250):
                last_pk = pk
                scanned += 1
                if scanned > scan or checked >= limit:
                    break
                if not native.isdigit() or int(native) <= 0 or native in seen:
                    continue
                seen.add(native)
                pid = int(native)
                if WikimediaPlayerEnrichment.objects.filter(
                    api_player_id=pid, checked_at__gte=cutoff,
                ).exists():
                    skipped += 1
                    continue
                profile = player_profile(pid)
                if (not profile or not profile["player"].get("birth_date")
                        or not profile["player"].get("name")):
                    skipped += 1
                    continue
                try:
                    result = enrich_one(pid, client=client, profile=profile)
                except WikimediaBudgetExhausted:
                    self.stdout.write("WIKIMEDIA: request budget reached; stopping")
                    break
                except WikimediaUnavailable as exc:
                    self.stdout.write(self.style.WARNING(
                        f"WIKIMEDIA: halted on external error {exc}"
                    ))
                    break
                checked += 1
                matched += result == "verified"
                unmatched += result == "unmatched"
        self.stdout.write(self.style.SUCCESS(
            "WIKIMEDIA: "
            f"scanned={scanned} checked={checked} matched={matched} "
            f"unmatched={unmatched} skipped={skipped} "
            f"HTTP={client.count}/{budget} last_source_pk={last_pk}; "
            "no football provider requests"
        ))
