from django.db import models

from .services.tiktok_crypto import (
    decrypt_secret,
    encrypt_secret,
)


class TikTokAccountCredential(models.Model):
    """
    Project-level TikTok account authorization.

    OAuth secrets are stored only as encrypted ciphertext.
    Client secrets remain environment configuration and never belong here.
    """

    integration_key = models.CharField(
        max_length=64,
        unique=True,
        default="magicscore-primary",
    )

    display_name = models.CharField(
        max_length=255,
        blank=True,
    )

    open_id = models.CharField(
        max_length=255,
        blank=True,
        db_index=True,
    )

    scope = models.TextField(
        blank=True,
    )

    token_type = models.CharField(
        max_length=32,
        blank=True,
    )

    access_token_ciphertext = models.TextField(
        blank=True,
    )

    refresh_token_ciphertext = models.TextField(
        blank=True,
    )

    access_token_expires_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    refresh_token_expires_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    authorized_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    last_refreshed_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    updated_at = models.DateTimeField(
        auto_now=True,
    )

    class Meta:
        ordering = ("integration_key",)

    def __str__(self):
        return self.display_name or self.integration_key

    def set_access_token(self, token: str) -> None:
        self.access_token_ciphertext = encrypt_secret(token)

    def get_access_token(self) -> str:
        return decrypt_secret(
            self.access_token_ciphertext
        )

    def set_refresh_token(self, token: str) -> None:
        self.refresh_token_ciphertext = encrypt_secret(token)

    def get_refresh_token(self) -> str:
        return decrypt_secret(
            self.refresh_token_ciphertext
        )


class WikimediaPlayerEnrichment(models.Model):
    """Verified cross-source mapping; never inferred from a name alone.

    One row per exact API-Football native player ID. Only explicitly matched
    Wikidata data may be displayed, with Wikipedia summaries attributed.
    """
    api_player_id = models.PositiveBigIntegerField(unique=True)
    wikidata_qid = models.CharField(max_length=24, blank=True)
    state = models.CharField(max_length=20, default="pending")
    data = models.JSONField(default=dict, blank=True)
    checked_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(fields=["state", "checked_at"], name="wm_player_enrich_state_idx"),
        ]
