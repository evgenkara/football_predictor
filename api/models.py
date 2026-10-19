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
    # Explicitly granted by a trusted server command; no payment/Telegram mutation.
    manual_pro_granted_at = models.DateTimeField(null=True, blank=True)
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
