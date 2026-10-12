from collections import Counter

from django.core.management.base import BaseCommand
from django.utils import timezone

from provider_data.models import (
    Provider,
    ProviderEntityIdentifier,
    ProviderEntityLink,
)


class Command(BaseCommand):
    help = "Backfill GOAL API identifier namespaces from existing entity links."

    def handle(self, *args, **options):
        provider = Provider.objects.get(slug="goal_api")

        counters = Counter()
        now = timezone.now()

        links = (
            ProviderEntityLink.objects
            .filter(provider=provider)
            .order_by("id")
        )

        for link in links:
            evidence = link.evidence or {}

            identifiers = [
                (
                    "goal_internal_id",
                    link.external_id,
                    True,
                ),
            ]

            api_id = evidence.get("apiId")

            if api_id not in (None, ""):
                identifiers.append(
                    ("api_id", str(api_id), False)
                )

            player_key = evidence.get("playerKey")

            if player_key not in (None, ""):
                identifiers.append(
                    ("player_key", str(player_key), False)
                )

            for namespace, external_id, primary in identifiers:
                external_id = str(external_id).strip()

                if not external_id:
                    continue

                existing = (
                    ProviderEntityIdentifier.objects
                    .filter(
                        provider=provider,
                        entity_type=link.entity_type,
                        namespace=namespace,
                        external_id=external_id,
                    )
                    .first()
                )

                if existing is not None:
                    if existing.entity_link_id != link.pk:
                        counters["COLLISION"] += 1

                        self.stderr.write(
                            "COLLISION "
                            f"{link.entity_type} "
                            f"{namespace}={external_id} "
                            f"link={existing.entity_link_id} "
                            f"candidate={link.pk}"
                        )
                        continue

                    existing.last_seen_at = now

                    if primary and not existing.is_primary:
                        existing.is_primary = True
                        existing.save(
                            update_fields=[
                                "last_seen_at",
                                "is_primary",
                            ]
                        )
                    else:
                        existing.save(
                            update_fields=["last_seen_at"]
                        )

                    counters["EXISTING"] += 1
                    continue

                ProviderEntityIdentifier.objects.create(
                    provider=provider,
                    entity_type=link.entity_type,
                    entity_link=link,
                    namespace=namespace,
                    external_id=external_id,
                    is_primary=primary,
                    first_seen_at=link.first_seen_at,
                    last_seen_at=now,
                    metadata={
                        "backfilled_from": (
                            "ProviderEntityLink/evidence"
                        ),
                    },
                )

                counters["CREATED"] += 1
                counters[
                    f"{link.entity_type}:{namespace}"
                ] += 1

        print("=" * 100)
        print("GOAL IDENTIFIER BACKFILL")
        print("=" * 100)

        for key in sorted(counters):
            print(f"{key:40} {counters[key]}")
