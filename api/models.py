import uuid
import hashlib

from django.conf import settings
from django.db import models


class ProductAccount(models.Model):
    """Cross-channel identity link; subscription state remains external."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="product_account",
    )
    telegram_subscriber = models.OneToOneField(
        "predictions.MagicscoreTelegramSubscriber",
        on_delete=models.SET_NULL,
        related_name="product_account",
        null=True,
        blank=True,
    )
    manual_pro_access = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)


class UserFavoriteTeam(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="favorite_teams",
    )
    team = models.ForeignKey(
        "football.Team",
        on_delete=models.CASCADE,
        related_name="user_favorites",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("created_at", "pk")
        constraints = [
            models.UniqueConstraint(
                fields=("user", "team"),
                name="unique_product_user_favorite_team",
            ),
        ]


def oauth_token_digest(value):
    return hashlib.sha256(str(value).encode("utf-8")).hexdigest()


class MobileAuthorizationCode(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    code_hash = models.CharField(max_length=64, unique=True)
    client_id = models.CharField(max_length=64)
    redirect_uri = models.CharField(max_length=255)
    code_challenge = models.CharField(max_length=128)
    expires_at = models.DateTimeField(db_index=True)
    consumed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)


class MobileRefreshToken(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    token_hash = models.CharField(max_length=64, unique=True)
    family_id = models.UUIDField(default=uuid.uuid4, db_index=True)
    client_id = models.CharField(max_length=64)
    expires_at = models.DateTimeField(db_index=True)
    revoked_at = models.DateTimeField(null=True, blank=True)
    replaced_by = models.ForeignKey(
        "self", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="replaces",
    )
    created_at = models.DateTimeField(auto_now_add=True)


class MobileAccessToken(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    token_hash = models.CharField(max_length=64, unique=True)
    refresh_token = models.ForeignKey(
        MobileRefreshToken, on_delete=models.CASCADE, related_name="access_tokens",
    )
    expires_at = models.DateTimeField(db_index=True)
    revoked_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)


class PaddleCheckoutIntent(models.Model):
    """Opaque server-created checkout identity, never a browser-provided user ID."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    environment = models.CharField(max_length=12, default="sandbox")
    claimed_subscription_id = models.CharField(max_length=96, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)


class PaddleSubscription(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    environment = models.CharField(max_length=12, default="sandbox")
    subscription_id = models.CharField(max_length=96, unique=True)
    customer_id = models.CharField(max_length=96, blank=True)
    price_id = models.CharField(max_length=96)
    status = models.CharField(max_length=32, default="unknown")
    current_period_ends_at = models.DateTimeField(null=True, blank=True)
    last_event_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)


class PaddleBillingEvent(models.Model):
    event_id = models.CharField(max_length=96, unique=True)
    subscription = models.ForeignKey(PaddleSubscription, on_delete=models.CASCADE)
    event_type = models.CharField(max_length=64)
    processed_at = models.DateTimeField(auto_now_add=True)
