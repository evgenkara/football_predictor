from django.contrib import admin

from chronicle.models import ChronicleEntry, CommunityDraft, CommunityPlatform, CommunityThread


@admin.register(ChronicleEntry)
class ChronicleEntryAdmin(admin.ModelAdmin):
    list_display = ("occurred_at", "category", "title", "importance", "visibility", "source_type")
    list_filter = ("category", "importance", "visibility", "source_type", "occurred_at")
    search_fields = ("event_key", "title", "description", "model_version", "source_ref")
    readonly_fields = ("created_at", "updated_at")
    date_hierarchy = "occurred_at"


@admin.register(CommunityPlatform)
class CommunityPlatformAdmin(admin.ModelAdmin):
    list_display = ("name", "slug", "default_language", "style_profile", "link_policy", "active")
    list_filter = ("default_language", "link_policy", "active")
    search_fields = ("name", "slug", "style_profile")
    readonly_fields = ("created_at", "updated_at")


@admin.register(CommunityThread)
class CommunityThreadAdmin(admin.ModelAdmin):
    list_display = (
        "platform", "name", "language", "status", "acquisition_code", "last_post_at", "next_post_at"
    )
    list_filter = ("platform", "language", "status")
    search_fields = ("name", "platform__name", "acquisition_code", "url")
    readonly_fields = ("created_at", "updated_at")
    list_select_related = ("platform",)


@admin.register(CommunityDraft)
class CommunityDraftAdmin(admin.ModelAdmin):
    list_display = (
        "platform", "thread", "chronicle_entry", "language", "status", "generated_at", "published_at"
    )
    list_filter = ("thread__platform", "language", "status", "chronicle_entry__category", "generated_at", "published_at")
    search_fields = (
        "chronicle_entry__event_key", "chronicle_entry__title", "thread__name", "title", "body"
    )
    readonly_fields = ("created_at", "updated_at")
    raw_id_fields = ("chronicle_entry", "thread")
    list_select_related = ("thread", "chronicle_entry")

    @admin.display(ordering="thread__platform__name")
    def platform(self, obj):
        return obj.thread.platform
