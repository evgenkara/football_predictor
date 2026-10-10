from django.core.management.base import BaseCommand

from provider_data.models import (
    CapabilityStatus,
    Provider,
    ProviderCapability,
    ProviderCapabilityCode,
    ProviderEndpoint,
    ProviderSourceKind,
)
from provider_data.adapters.goal_api import GoalApiAdapter
from provider_data.services.goal_quota import configure_goal_quota


PROVIDER_SLUG = "goal_api"


class Command(BaseCommand):
    help = "Register/update GOAL API in Provider Foundation."

    def handle(self, *args, **options):
        provider, created = Provider.objects.update_or_create(
            slug=PROVIDER_SLUG,
            defaults={
                "name": "GOAL API",
                "source_kind": ProviderSourceKind.AGGREGATOR,
                "base_url": "https://api.goal-api.com/v1",
                "is_enabled": True,
                "metadata": {
                    "auth": "bearer",
                    "api_key_env": "GOAL_API_KEY",
                    "primary_external_id": "goal_internal_id",
                    "secondary_external_id": "apiId",
                    "free_daily_request_limit_observed": 1000,
                    "historical_availability_timestamp": "unknown",
                    "upstream_lineage": {
                        "status": "suspected",
                        "provider": "apifootball_com",
                        "evidence": "entity IDs observed to align during 2026-10-06 probe",
                    },
                    "probe": {
                        "date": "2026-10-06",
                        "status": "passed",
                        "notes": (
                            "Strong historical fixture, lineup, formation and "
                            "team-stat coverage. Player match stats absent in "
                            "cross-league sample."
                        ),
                    },
                },
            },
        )

        capabilities = {
            ProviderCapabilityCode.FIXTURES: {
                "status": CapabilityStatus.RESEARCH,
                "priority": 60,
                "supports_history": True,
                "supports_prematch": True,
                "supports_live": False,
                "supports_postmatch": True,
                "metadata": {
                    "tested": True,
                    "fixture_formation_available": True,
                },
            },
            ProviderCapabilityCode.RESULTS: {
                "status": CapabilityStatus.RESEARCH,
                "priority": 60,
                "supports_history": True,
                "supports_prematch": False,
                "supports_live": False,
                "supports_postmatch": True,
                "metadata": {"tested": True},
            },
            ProviderCapabilityCode.LINEUPS: {
                "status": CapabilityStatus.RESEARCH,
                "priority": 60,
                "supports_history": True,
                # Historical XI is proven.
                # Prematch availability timing is NOT proven yet.
                "supports_prematch": False,
                "supports_live": False,
                "supports_postmatch": True,
                "metadata": {
                    "tested": True,
                    "prematch_causality": "not_yet_measured",
                    "archive_detail_gaps_observed": True,
                },
            },
            ProviderCapabilityCode.TEAM_MATCH_STATS: {
                "status": CapabilityStatus.RESEARCH,
                "priority": 60,
                "supports_history": True,
                "supports_prematch": False,
                "supports_live": False,
                "supports_postmatch": True,
                "metadata": {
                    "tested": True,
                    "duplicate_stat_types_observed": True,
                    "missing_as_zero_risk": True,
                },
            },
            ProviderCapabilityCode.EVENTS: {
                "status": CapabilityStatus.RESEARCH,
                "priority": 70,
                "supports_history": True,
                "supports_prematch": False,
                "supports_live": False,
                "supports_postmatch": True,
                "metadata": {
                    "tested": True,
                    "goal_events_available": True,
                    "substitutions_available": True,
                    "cards_endpoint_reliability": "uncertain",
                },
            },
            ProviderCapabilityCode.TEAM_IDENTITY: {
                "status": CapabilityStatus.RESEARCH,
                "priority": 60,
                "supports_history": True,
                "supports_prematch": True,
                "supports_live": False,
                "supports_postmatch": True,
                "metadata": {
                    "primary_id": "goal_internal_id",
                    "secondary_id": "apiId",
                },
            },
            ProviderCapabilityCode.PLAYER_IDENTITY: {
                "status": CapabilityStatus.RESEARCH,
                "priority": 60,
                "supports_history": True,
                "supports_prematch": True,
                "supports_live": False,
                "supports_postmatch": True,
                "metadata": {
                    "primary_id": "goal_internal_id",
                    "secondary_id": "apiId/playerKey",
                },
            },
            ProviderCapabilityCode.TOURNAMENT_IDENTITY: {
                "status": CapabilityStatus.RESEARCH,
                "priority": 60,
                "supports_history": True,
                "supports_prematch": True,
                "supports_live": False,
                "supports_postmatch": True,
                "metadata": {
                    "primary_id": "goal_internal_id",
                    "secondary_id": "apiId",
                },
            },
            ProviderCapabilityCode.SEASON_IDENTITY: {
                "status": CapabilityStatus.RESEARCH,
                "priority": 60,
                "supports_history": True,
                "supports_prematch": True,
                "supports_live": False,
                "supports_postmatch": True,
                "metadata": {
                    "season_identity": "leagueYear + tournament identity",
                },
            },

            # Explicitly record negative evidence instead of silently
            # pretending that this layer exists.
            ProviderCapabilityCode.PLAYER_MATCH_STATS: {
                "status": CapabilityStatus.DISABLED,
                "priority": 100,
                "supports_history": False,
                "supports_prematch": False,
                "supports_live": False,
                "supports_postmatch": False,
                "metadata": {
                    "reason": "0/144 in cross-league historical probe",
                    "probe_date": "2026-10-06",
                },
            },
        }

        for capability, defaults in capabilities.items():
            row, cap_created = ProviderCapability.objects.update_or_create(
                provider=provider,
                capability=capability,
                defaults=defaults,
            )

            action = "CREATE" if cap_created else "UPDATE"

            self.stdout.write(
                f"{action:6} "
                f"{row.provider.slug:12} "
                f"{row.capability:24} "
                f"{row.status}"
            )

        for definition in GoalApiAdapter.endpoints:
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
                        "implementation_status": "implemented",
                        "collection_owner": "legacy",
                        "legacy_overlap_guard": True,
                        "shared_goal_quota_required": True,
                    },
                },
            )

        policy = configure_goal_quota(provider)

        action = "CREATED" if created else "UPDATED"

        self.stdout.write("")
        self.stdout.write(
            self.style.SUCCESS(
                f"{action}: {provider.slug} / {provider.name}"
            )
        )
        self.stdout.write(
            "QUOTA: 1000 requests/calendar day, UTC; "
            f"ledger_complete_from={policy.metadata['ledger_complete_from_utc']}"
        )
