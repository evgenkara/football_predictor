from django.contrib import admin

from provider_data.models import (
    Provider,
    ProviderCollectionTask,
    ProviderEndpoint,
    ProviderMatchEventObservation,
    ProviderNormalizationAttempt,
    ProviderProductProjection,
    ProviderQuotaPolicy,
    ProviderQuotaWindow,
    ProviderRequestMetric,
    ProviderRequestReservation,
)


@admin.register(Provider)
class ProviderAdmin(admin.ModelAdmin):
    list_display = ("slug", "name", "source_kind", "is_enabled", "updated_at")
    list_filter = ("source_kind", "is_enabled")
    search_fields = ("slug", "name")


@admin.register(ProviderEndpoint)
class ProviderEndpointAdmin(admin.ModelAdmin):
    list_display = ("provider", "key", "capability", "quota_cost", "is_enabled")
    list_filter = ("provider", "capability", "is_enabled")


@admin.register(ProviderQuotaPolicy)
class ProviderQuotaPolicyAdmin(admin.ModelAdmin):
    list_display = (
        "provider", "name", "endpoint", "lane", "window_kind",
        "limit_units", "is_unlimited", "reserve_units", "is_enabled",
    )
    list_filter = ("provider", "window_kind", "lane", "is_enabled", "is_unlimited")


@admin.register(ProviderQuotaWindow)
class ProviderQuotaWindowAdmin(admin.ModelAdmin):
    list_display = (
        "policy", "window_start", "window_end", "used_units",
        "observed_remaining", "status", "cooldown_until",
    )
    readonly_fields = (
        "policy", "window_start", "window_end", "configured_limit",
        "used_units", "observed_remaining", "status", "cooldown_until",
        "metadata", "created_at", "updated_at",
    )


@admin.register(ProviderRequestReservation)
class ProviderRequestReservationAdmin(admin.ModelAdmin):
    list_display = (
        "provider", "endpoint", "lane", "cost_units", "status", "reserved_at",
    )
    list_filter = ("provider", "lane", "status")
    readonly_fields = tuple(field.name for field in ProviderRequestReservation._meta.fields)


admin.site.register(ProviderRequestMetric)
admin.site.register(ProviderCollectionTask)
admin.site.register(ProviderNormalizationAttempt)
admin.site.register(ProviderMatchEventObservation)
admin.site.register(ProviderProductProjection)

# Register your models here.
