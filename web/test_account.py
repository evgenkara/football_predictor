from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from api.models import UserFavoriteTeam
from football.models import Team
from predictions.services.product_entitlements import (
    FREE,
    PLUS,
    ProductEntitlement,
)


User = get_user_model()


class AccountCenterTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="web3-user",
            password="test-password-123",
            email="web3@example.com",
        )

    def test_account_requires_login(self):
        response = self.client.get(
            reverse("web:account")
        )

        self.assertEqual(
            response.status_code,
            302,
        )

        self.assertIn(
            reverse("web:account-login"),
            response.url,
        )

    def test_login_page_renders(self):
        response = self.client.get(
            reverse("web:account-login")
        )

        self.assertEqual(
            response.status_code,
            200,
        )

        self.assertContains(
            response,
            "MAGICSCORE ACCOUNT",
        )

        self.assertContains(
            response,
            "Создать аккаунт",
        )

    def test_free_account_renders(self):
        self.client.force_login(
            self.user
        )

        response = self.client.get(
            reverse("web:account")
        )

        self.assertEqual(
            response.status_code,
            200,
        )

        self.assertContains(
            response,
            "FREE",
        )

        self.assertContains(
            response,
            "Избранные команды",
        )

    @patch(
        "web.account_views."
        "ProductEntitlementService.for_user"
    )
    def test_plus_account_renders_trial(
        self,
        mocked,
    ):
        mocked.return_value = ProductEntitlement(
            plan=PLUS,
            is_trial=True,
            trial_ends_at=None,
            subscription_status="trial",
            renews_at=None,
            features={},
            is_admin=False,
        )

        self.client.force_login(
            self.user
        )

        response = self.client.get(
            reverse("web:account")
        )

        self.assertEqual(
            response.status_code,
            200,
        )

        self.assertContains(
            response,
            "PLUS",
        )

        self.assertContains(
            response,
            "Пробный период",
        )

    def test_favorite_is_visible_and_removable(self):
        team = Team.objects.create(
            name="Favorite FC",
        )

        favorite = (
            UserFavoriteTeam.objects.create(
                user=self.user,
                team=team,
            )
        )

        self.client.force_login(
            self.user
        )

        response = self.client.get(
            reverse("web:account")
        )

        self.assertContains(
            response,
            "Favorite FC",
        )

        response = self.client.post(
            reverse(
                "web:account-favorite-delete",
                args=[favorite.pk],
            )
        )

        self.assertEqual(
            response.status_code,
            302,
        )

        self.assertFalse(
            UserFavoriteTeam.objects
            .filter(pk=favorite.pk)
            .exists()
        )

    def test_cannot_delete_other_users_favorite(self):
        other = User.objects.create_user(
            username="other-user",
            password="test-password-123",
        )

        team = Team.objects.create(
            name="Other FC",
        )

        favorite = (
            UserFavoriteTeam.objects.create(
                user=other,
                team=team,
            )
        )

        self.client.force_login(
            self.user
        )

        response = self.client.post(
            reverse(
                "web:account-favorite-delete",
                args=[favorite.pk],
            )
        )

        self.assertEqual(
            response.status_code,
            404,
        )

        self.assertTrue(
            UserFavoriteTeam.objects
            .filter(pk=favorite.pk)
            .exists()
        )


class AccountRegistrationTests(TestCase):

    def test_registration_page_renders(self):
        response = self.client.get(
            reverse("web:account-register")
        )

        self.assertEqual(
            response.status_code,
            200,
        )

        self.assertContains(
            response,
            "MAGICSCORE ACCOUNT",
        )

        self.assertContains(
            response,
            "Создать аккаунт",
        )

    def test_registration_creates_and_logs_in_user(self):
        response = self.client.post(
            reverse("web:account-register"),
            {
                "username": "new-magicscore-user",
                "email": "new@example.com",
                "password1": "VeryStrongPass2026!",
                "password2": "VeryStrongPass2026!",
            },
        )

        self.assertEqual(
            response.status_code,
            302,
        )

        user = User.objects.get(
            username="new-magicscore-user"
        )

        self.assertEqual(
            user.email,
            "new@example.com",
        )

        self.assertEqual(
            int(
                self.client.session[
                    "_auth_user_id"
                ]
            ),
            user.pk,
        )
