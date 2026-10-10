from django.core.management.base import BaseCommand

from provider_data.models import Provider, ProviderEndpoint, ProviderSourceKind
from provider_data.services.oddspapi_quota import configure_oddspapi_quota


class Command(BaseCommand):
    help = "Create OddsPapi quota control-plane rows; performs no HTTP or football writes."

    def handle(self, *args, **options):
        provider, _ = Provider.objects.update_or_create(
            slug="oddspapi",
            defaults={
                "name": "OddsPapi",
                "source_kind": ProviderSourceKind.DATA_VENDOR,
                "base_url": "https://api.oddspapi.io/v4",
                "is_enabled": True,
                "metadata": {"staging_raw_only": True},
            },
        )
        ProviderEndpoint.objects.update_or_create(
            provider=provider,
            key="fixtures",
            defaults={
                "capability": "odds",
                "path_template": "/fixtures",
                "quota_cost": 1,
                "is_enabled": True,
                "retry_policy": {"max_attempts": 1, "retry_429": False},
                "metadata": {"staging_raw_only": True},
            },
        )
        policy = configure_oddspapi_quota(provider)
        self.stdout.write(self.style.SUCCESS(
            f"oddspapi quota policy {policy.pk} ready; HTTP remains fail-closed pending reconciliation"
        ))
