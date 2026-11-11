"""Read-only product projection of provider-native archive entities.

Local ProviderArchiveReceipt remains the lossless source of truth. VPS stores
latest complete provider-native JSON per endpoint/entity, not every wire body.
Identity refs are descriptive only, never unverified FK joins.
"""
from django.db import models


def player_search_names(data):
    """Return bounded normalized names from a verified saved player card."""
    payload = data if isinstance(data, dict) else {}
    player = payload.get("player")
    if isinstance(player, dict):
        payload = player

    def clean(key):
        return " ".join(str(payload.get(key) or "").casefold().split())[:255]

    return clean("name"), clean("firstname"), clean("lastname")


class ProviderProductEntity(models.Model):
    identity_hash = models.CharField(max_length=64, unique=True)
    provider_slug = models.CharField(max_length=64, db_index=True)
    entity_type = models.CharField(max_length=40, db_index=True)
    external_id = models.CharField(max_length=128, db_index=True)
    source_endpoint = models.CharField(max_length=500)
    source_pointer = models.CharField(max_length=255, blank=True)
    source_observation_id = models.PositiveBigIntegerField()
    source_receipt_id = models.PositiveBigIntegerField()
    observed_at = models.DateTimeField(db_index=True)
    raw_sha256 = models.CharField(max_length=64)
    data = models.JSONField()
    search_name = models.CharField(max_length=255, blank=True, default="", db_index=True)
    search_first_name = models.CharField(max_length=255, blank=True, default="", db_index=True)
    search_last_name = models.CharField(max_length=255, blank=True, default="", db_index=True)
    canonical_model = models.CharField(max_length=80, blank=True)
    canonical_id = models.PositiveBigIntegerField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(
                fields=("provider_slug", "entity_type", "external_id"),
                name="product_native_lookup_idx",
            ),
        ]

    def save(self, *args, **kwargs):
        if self.provider_slug == "api_football" and self.entity_type == "player":
            (
                self.search_name,
                self.search_first_name,
                self.search_last_name,
            ) = player_search_names(self.data)
            if kwargs.get("update_fields") is not None:
                kwargs["update_fields"] = list(dict.fromkeys([
                    *kwargs["update_fields"],
                    "search_name", "search_first_name", "search_last_name",
                ]))
        return super().save(*args, **kwargs)
