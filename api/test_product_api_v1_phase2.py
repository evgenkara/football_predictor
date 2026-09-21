from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from api.models import ProductAccount, UserFavoriteTeam
from football.models import Team
from predictions.models import (
    MagicscoreTelegramSubscriber,
    MagicscoreTelegramSubscription,
)
from predictions.services.product_entitlements import (
    PRODUCT_FEATURES,
    ProductEntitlementService,
)


class ProductApiV1Phase2Tests(TestCase):
    @classmethod
    def setUpTestData(cls):
        user_model = get_user_model()
        cls.user = user_model.objects.create_user(
            username="product-user",
            email="product@example.com",
            password="test-password",
        )
        cls.other_user = user_model.objects.create_user(
            username="other-user",
            password="test-password",
        )
        cls.team = Team.objects.create(name="Favorite FC")
        cls.other_team = Team.objects.create(name="Other FC")

    def authenticate(self, user=None):
        self.client.force_login(user or self.user)

    def link_subscriber(self, *, plan="free", expires_at=None, is_admin=False):
        subscriber = MagicscoreTelegramSubscriber.objects.create(
            telegram_user_id=1000 + MagicscoreTelegramSubscriber.objects.count(),
            chat_id=2000 + MagicscoreTelegramSubscriber.objects.count(),
            plan=plan,
            plan_expires_at=expires_at,
            is_admin=is_admin,
        )
        ProductAccount.objects.create(
            user=self.user,
            telegram_subscriber=subscriber,
        )
        return subscriber

    def test_me_requires_authentication_without_redirect(self):
        response = self.client.get(reverse("api_v1:me"))

        self.assertEqual(response.status_code, 401)
        self.assertEqual(response["Content-Type"], "application/json")

    def test_authenticated_me_returns_identity_and_free_entitlement(self):
        self.authenticate()

        response = self.client.get(reverse("api_v1:me"))

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(
            payload["user"],
            {
                "id": self.user.pk,
                "username": "product-user",
                "email": "product@example.com",
            },
        )
        self.assertEqual(payload["entitlement"]["plan"], "FREE")
        self.assertFalse(payload["entitlement"]["is_admin"])

    def test_subscription_returns_free_for_unlinked_user(self):
        self.authenticate()

        response = self.client.get(reverse("api_v1:subscription"))

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["plan"], "FREE")
        self.assertEqual(payload["status"], "free")
        self.assertFalse(payload["is_trial"])
        self.assertIsNone(payload["trial_ends_at"])

    def test_linked_plus_and_pro_plans_resolve_from_telegram_state(self):
        subscriber = self.link_subscriber(plan="plus")
        self.authenticate()

        plus = self.client.get(reverse("api_v1:subscription")).json()
        self.assertEqual(plus["plan"], "PLUS")
        self.assertEqual(plus["status"], "active")

        subscriber.plan = "pro"
        subscriber.save(update_fields=["plan", "last_seen_at"])
        pro = self.client.get(reverse("api_v1:subscription")).json()
        self.assertEqual(pro["plan"], "PRO")
        self.assertTrue(pro["features"]["market_edge"])

    def test_trial_is_normalized(self):
        expires_at = timezone.now() + timedelta(days=30)
        self.link_subscriber(plan="plus", expires_at=expires_at)
        self.authenticate()

        payload = self.client.get(reverse("api_v1:subscription")).json()

        self.assertEqual(payload["plan"], "PLUS")
        self.assertEqual(payload["status"], "trial")
        self.assertTrue(payload["is_trial"])
        self.assertEqual(
            timezone.datetime.fromisoformat(payload["trial_ends_at"]),
            expires_at,
        )

    def test_pro_upgrade_ignores_canceled_plus_recurring_record(self):
        subscriber = self.link_subscriber(
            plan="pro",
            expires_at=timezone.now() + timedelta(days=10),
        )
        MagicscoreTelegramSubscription.objects.create(
            subscriber=subscriber,
            plan="plus",
            status="canceled",
            stars_amount=100,
            invoice_payload="historical-plus",
            auto_renew=False,
        )

        entitlement = ProductEntitlementService.for_subscriber(subscriber)

        self.assertEqual(entitlement.plan, "pro")
        self.assertEqual(entitlement.subscription_status, "active")
        self.assertIsNone(entitlement.renews_at)

    def test_admin_gets_pro_and_full_current_feature_access(self):
        subscriber = self.link_subscriber(plan="free", is_admin=True)

        entitlement = ProductEntitlementService.for_subscriber(subscriber)

        self.assertEqual(entitlement.plan, "pro")
        self.assertTrue(entitlement.is_admin)
        self.assertTrue(all(entitlement.features.values()))

    def test_feature_map_is_deterministic_outside_api_view(self):
        subscriber = MagicscoreTelegramSubscriber(
            plan="plus",
            plan_expires_at=None,
            is_admin=False,
        )

        entitlement = ProductEntitlementService.for_subscriber(subscriber)

        self.assertEqual(tuple(entitlement.features), PRODUCT_FEATURES)
        self.assertTrue(entitlement.features["official_picks"])
        self.assertTrue(entitlement.features["high_confidence"])
        self.assertFalse(entitlement.features["market_edge"])

    def test_favorites_empty_add_idempotent_list_and_delete(self):
        self.authenticate()
        list_url = reverse("api_v1:favorites")

        self.assertEqual(self.client.get(list_url).json()["teams"], [])

        created = self.client.post(
            list_url,
            {"type": "team", "id": self.team.pk},
            content_type="application/json",
        )
        self.assertEqual(created.status_code, 201)
        favorite_id = created.json()["favorite"]["favorite_id"]

        existing = self.client.post(
            list_url,
            {"type": "team", "id": self.team.pk},
            content_type="application/json",
        )
        self.assertEqual(existing.status_code, 200)
        self.assertEqual(
            existing.json()["favorite"]["favorite_id"],
            favorite_id,
        )
        self.assertEqual(UserFavoriteTeam.objects.count(), 1)

        listed = self.client.get(list_url).json()["teams"]
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]["team"]["id"], self.team.pk)

        deleted = self.client.delete(
            reverse("api_v1:favorite-detail", args=(favorite_id,))
        )
        self.assertEqual(deleted.status_code, 204)
        self.assertFalse(UserFavoriteTeam.objects.exists())

    def test_cannot_delete_another_users_favorite(self):
        favorite = UserFavoriteTeam.objects.create(
            user=self.other_user,
            team=self.other_team,
        )
        self.authenticate()

        response = self.client.delete(
            reverse("api_v1:favorite-detail", args=(favorite.pk,))
        )

        self.assertEqual(response.status_code, 404)
        self.assertTrue(UserFavoriteTeam.objects.filter(pk=favorite.pk).exists())

    def test_invalid_team_and_unauthenticated_mutation_are_rejected(self):
        url = reverse("api_v1:favorites")
        unauthenticated = self.client.post(
            url,
            {"type": "team", "id": self.team.pk},
            content_type="application/json",
        )
        self.assertEqual(unauthenticated.status_code, 401)

        self.authenticate()
        invalid = self.client.post(
            url,
            {"type": "team", "id": 999999},
            content_type="application/json",
        )
        self.assertEqual(invalid.status_code, 404)
        self.assertEqual(invalid.json()["error"]["code"], "team_not_found")
