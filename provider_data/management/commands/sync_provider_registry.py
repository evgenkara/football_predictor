from django.core.management.base import BaseCommand

from provider_data.adapters.registry import load_builtin_adapters
from provider_data.models import CapabilityStatus, Provider, ProviderCapability, ProviderEndpoint


class Command(BaseCommand):
    help = "Preview or synchronize declarative provider adapter endpoints."

    def add_arguments(self, parser):
        parser.add_argument("--commit", action="store_true")

    def handle(self, *args, **options):
        commit = options["commit"]
        registry = load_builtin_adapters()
        changes = []
        for slug in registry.slugs():
            adapter_type = registry._types[slug]
            provider = Provider.objects.filter(slug=slug).first()
            if provider is None:
                changes.append(f"CREATE provider {slug}")
                if not commit:
                    continue
                provider = Provider.objects.create(slug=slug, name=slug.replace("_", " ").title())
            for definition in adapter_type.endpoints:
                changes.append(
                    f"UPSERT {slug}:{definition.key} capability={definition.capability} "
                    f"cost={definition.quota_cost}"
                )
                if commit:
                    ProviderCapability.objects.update_or_create(
                        provider=provider,
                        capability=definition.capability,
                        defaults={
                            "status": (
                                CapabilityStatus.RESEARCH
                                if definition.operational
                                else CapabilityStatus.DISABLED
                            ),
                            "metadata": {
                                "implementation_status": (
                                    "implemented" if definition.operational else "unsupported"
                                ),
                            },
                        },
                    )
                    ProviderEndpoint.objects.update_or_create(
                        provider=provider,
                        key=definition.key,
                        defaults={
                            "capability": definition.capability,
                            "path_template": definition.path_template,
                            "quota_cost": definition.quota_cost,
                            "retry_policy": dict(definition.retry_policy),
                            "is_enabled": definition.operational,
                            "metadata": {
                                **dict(definition.metadata),
                                "implementation_status": (
                                    "implemented" if definition.operational else "unsupported"
                                ),
                                # Registry sync must never silently start a
                                # second collector beside legacy cron/systemd.
                                # An audited cutover changes this to ``v2``
                                # only after the legacy owner is stopped.
                                "collection_owner": "legacy",
                                "legacy_overlap_guard": True,
                            },
                        },
                    )
        self.stdout.write("DRY RUN" if not commit else "COMMITTED")
        for line in changes:
            self.stdout.write(line)
