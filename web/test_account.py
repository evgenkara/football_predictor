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

    def test_old_pricing_url_redirects_and_purchase_links_are_hidden(self):
        self.assertEqual(self.client.get(reverse("web:pricing")).status_code, 302)
        self.assertEqual(self.client.get(reverse("web:pricing")).url, reverse("web:account-register"))
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(reverse("web:pricing")).url, reverse("web:account"))
        page = self.client.get(reverse("web:account"))
        self.assertContains(page, "Аналитика доступна бесплатно")
        self.assertNotContains(page, "Оформить PRO")
        self.assertNotContains(page, "paddle-checkout")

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

        self.assertContains(response, "FREE")
        self.assertNotContains(response, "Всё из PLUS")
        self.assertNotContains(response, "plan-plus")
        # Existing trial state stays in backend; no public PLUS offer.
        self.assertEqual(response.context["entitlement"].plan, PLUS)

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

    def test_registration_preserves_safe_return_path(self):
        target = reverse("web:match-detail", args=[123])
        response = self.client.post(reverse("web:account-register"), {
            "username": "return-user", "email": "return@example.com",
            "password1": "VeryStrongPass2026!", "password2": "VeryStrongPass2026!",
            "next": target,
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, target)

    def test_registration_rejects_external_redirect(self):
        response = self.client.post(reverse("web:account-register"), {
            "username": "safe-user", "email": "safe@example.com",
            "password1": "VeryStrongPass2026!", "password2": "VeryStrongPass2026!",
            "next": "https://evil.example/collect",
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("web:account"))

    def test_register_blocks_case_insensitive_duplicate_email(self):
        User.objects.create_user(
            username="existing-other", password="Strong2026!Pass",
            email="Unique@Example.com",
        )
        response = self.client.post(
            reverse("web:account-register"),
            {
                "username": "dup-signup",
                "email": " unique@example.COM ",
                "password1": "VeryStrongPass2026!",
                "password2": "VeryStrongPass2026!",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Этот email уже зарегистрирован.")
        self.assertFalse(User.objects.filter(username="dup-signup").exists())

    def test_database_rejects_case_and_space_duplicate(self):
        from django.db import IntegrityError, transaction
        User.objects.create_user(
            username="db-first", password="Strong2026!Pass",
            email="DbCase@Example.com",
        )
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                User.objects.create_user(
                    username="db-duplicate", password="Strong2026!Pass",
                    email=" dbcase@example.COM ",
                )
        self.assertFalse(User.objects.filter(username="db-duplicate").exists())

    def test_register_requires_email(self):
        response = self.client.post(
            reverse("web:account-register"),
            {
                "username": "missing-email",
                "email": "",
                "password1": "VeryStrongPass2026!",
                "password2": "VeryStrongPass2026!",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(User.objects.filter(username="missing-email").exists())


class PasswordResetAccountTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="reset-user", password="OriginalPass2026!",
            email="reset@example.com",
        )

    def test_unknown_email_does_not_enumerate_account(self):
        from django.test import override_settings
        with override_settings(
            MAILERS={"default": {"BACKEND": "django.core.mail.backends.locmem.EmailBackend", "OPTIONS": {}}},
        ):
            from django.core import mail
            from django.core.mail import get_connection
            get_connection()
            response = self.client.post(reverse("web:password-reset"), {
                "email": "absent@example.com",
            })
            self.assertEqual(response.status_code, 302)
            self.assertEqual(len(mail.outbox), 0)

    def test_reset_token_from_mail_changes_password_once(self):
        from django.test import override_settings
        from django.core import mail
        from urllib.parse import urlsplit
        import re
        with override_settings(
            MAILERS={"default": {"BACKEND": "django.core.mail.backends.locmem.EmailBackend", "OPTIONS": {}}},
        ):
            from django.core.mail import get_connection
            get_connection()
            response = self.client.post(reverse("web:password-reset"), {
                "email": "reset@example.com",
            })
            self.assertEqual(response.status_code, 302)
            self.assertEqual(len(mail.outbox), 1)
            url = re.search(r"https?://[^\s]+", mail.outbox[0].body).group(0)
            token_url = urlsplit(url).path
            begin = self.client.get(token_url)
            self.assertEqual(begin.status_code, 302)
            confirm = begin.url
            done = self.client.post(confirm, {
                "new_password1": "ChangedStrongPass2026!",
                "new_password2": "ChangedStrongPass2026!",
            })
            self.assertRedirects(done, reverse("web:password-reset-complete"))
            self.user.refresh_from_db()
            self.assertTrue(self.user.check_password("ChangedStrongPass2026!"))
            self.assertNotEqual(self.client.get(token_url).status_code, 500)

    def test_login_page_has_reset_link(self):
        response = self.client.get(reverse("web:account-login"))
        self.assertContains(response, reverse("web:password-reset"))


class ManualProAccountTests(TestCase):
    def test_grant_is_isolated_from_telegram_and_payment_records(self):
        from api.models import ProductAccount
        from predictions.services.product_entitlements import (
            PRO, ProductEntitlementService,
        )
        user = User.objects.create_user(
            username="private-pro", password="Strong2026!Pass",
            email="private-pro@example.com",
        )
        self.assertEqual(ProductEntitlementService.for_user(user).plan, FREE)
        account, _ = ProductAccount.objects.get_or_create(user=user)
        account.manual_pro_access = True
        account.save(update_fields=["manual_pro_access"])
        entitlement = ProductEntitlementService.for_user(user)
        self.assertEqual(entitlement.plan, PRO)
        self.assertFalse(entitlement.is_admin)
        self.assertFalse(entitlement.is_trial)
        self.assertEqual(entitlement.subscription_status, "active")
        self.assertTrue(entitlement.features["btts"])
        self.client.force_login(user)
        response = self.client.get(reverse("web:account"))
        self.assertContains(response, "PRO")
        self.assertNotContains(response, "PRO · ADMIN")
        account.manual_pro_access = False
        account.save(update_fields=["manual_pro_access"])
        self.assertEqual(ProductEntitlementService.for_user(user).plan, FREE)
