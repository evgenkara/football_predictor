from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from football.models import Match
from provider_data.models import ProviderCapabilityCode
from provider_data.services.product_projection import ProductProjectionService


class Command(BaseCommand):
    help = "Preview/materialize compact provider product projections; no HTTP."

    def add_arguments(self, parser):
        parser.add_argument("--past-days", type=int, default=3)
        parser.add_argument("--future-days", type=int, default=14)
        parser.add_argument("--chunk-size", type=int, default=500)
        parser.add_argument("--commit", action="store_true")

    def handle(self, *args, **options):
        if options["chunk_size"] < 1 or options["chunk_size"] > 10000:
            raise CommandError("invalid --chunk-size")
        now = timezone.now()
        matches = Match.objects.filter(
            start_timestamp__gte=now - timedelta(days=options["past_days"]),
            start_timestamp__lt=now + timedelta(days=options["future_days"]),
        ).order_by("pk")
        service = ProductProjectionService()
        scanned = projected = created = 0
        for match_id in matches.values_list("pk", flat=True).iterator(
            chunk_size=options["chunk_size"],
        ):
            scanned += 1
            for capability in (
                ProviderCapabilityCode.TEAM_MATCH_STATS,
                ProviderCapabilityCode.LINEUPS,
                ProviderCapabilityCode.EVENTS,
            ):
                candidate = service.build(match_id, capability, cutoff=now)
                if candidate is None:
                    continue
                projected += 1
                if options["commit"]:
                    _, was_created = service.persist(candidate)
                    created += int(was_created)
        self.stdout.write(
            f"{'COMMIT' if options['commit'] else 'DRY RUN'} "
            f"matches={scanned} projections={projected} created={created}"
        )
