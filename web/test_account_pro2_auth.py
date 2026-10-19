"""PRO 2.0 account, unique email, token reset and manual grant regression."""
from io import StringIO
import re

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.cache import cache
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import IntegrityError, transaction
from django.test import TestCase, override_settings
from django.urls import reverse

from api.models import ProductAccount
from predictions.services.product_entitlements import (
    PLUS, PRO, ProductEntitlementService,
)

User = get_user_model()
PASSWORD = "StrongPassw0rd!2026"


class AccountPro2Tests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(
            username="existing-account", email="Existing@example.com",
            password=PASSWORD,
        )

    def test_public_plan_list_has_free_and_pro_only_and_accurate_status(self):
        self.client.force_login(self.user)
        page = self.client.get(reverse("web:account"))
        self.assertEqual([p["key"] for p in page.context["plans"]], ["free", "pro"])
        self.assertContains(page, "Magicscore Analytics 2.0")
        self.assertContains(page, "Оплата скоро")
        self.assertContains(page, "Тоталы, ОЗ и точный счёт")
        self.assertNotContains(page, "Всё из PLUS")

    def test_legacy_plus_remains_effective_but_not_new_sale(self):
        from unittest.mock import patch
        from predictions.services.product_entitlements import ProductEntitlement
        legacy = ProductEntitlement(
            plan=PLUS, is_trial=True, trial_ends_at=None,
            subscription_status="trial", renews_at=None, features={},
            is_admin=False,
        )
        self.client.force_login(self.user)
        with patch("web.account_views.ProductEntitlementService.for_user",
                   return_value=legacy):
            response = self.client.get(reverse("web:account"))
        self.assertEqual([p["key"] for p in response.context["plans"]],
                         ["free", "pro"])
        self.assertContains(response, "Ваш прежний PLUS")
        self.assertContains(response, "Пробный период")

    def test_required_and_case_insensitive_unique_email(self):
        url = reverse("web:account-register")
        for email in ("", " existing@EXAMPLE.com ", "EXISTING@example.com"):
            with self.subTest(email=email):
                user_count = User.objects.count()
                resp = self.client.post(url, {
                    "username": "registration-unique-user",
                    "email": email,
                    "password1": PASSWORD, "password2": PASSWORD,
                })
                self.assertEqual(resp.status_code, 200)
                self.assertIn("email", resp.context["form"].errors)
                self.assertEqual(User.objects.count(), user_count)
        success = self.client.post(url, {
            "username": "unique-valid-user",
            "email": "  NEW@Example.com  ",
            "password1": PASSWORD, "password2": PASSWORD,
        })
        self.assertEqual(success.status_code, 302)
        self.assertEqual(User.objects.get(username="unique-valid-user").email,
                         "new@example.com")

    def test_db_index_prevents_bypass_and_casefold_duplicate(self):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                User.objects.create_user(
                    username="direct-duplicate",
                    email=" EXISTING@EXAMPLE.COM  ", password=PASSWORD,
                )
        self.assertFalse(User.objects.filter(username="direct-duplicate").exists())

    def test_manual_grant_exact_superuser_only_and_reversible(self):
        admin = User.objects.create_superuser(
            username="command-admin",
            email="admin-confirmed@example.com", password=PASSWORD,
        )
        def cmd(*args):
            out = StringIO()
            call_command(
                "set_magicscore_pro_access",
                "--username", "command-admin",
                "--email", "ADMIN-confirmed@EXAMPLE.COM",
                *args, stdout=out,
            )
            return out.getvalue()
        self.assertIn("DRY RUN", cmd("--grant"))
        self.assertFalse(ProductAccount.objects.filter(user=admin).exists())
        self.assertIn("GRANT COMPLETE", cmd("--grant", "--apply"))
        self.assertEqual(ProductEntitlementService.for_user(admin).plan, PRO)
        self.assertEqual(ProductEntitlementService.for_user(self.user).plan, "free")
        page = self.client.get(reverse("web:account-login"))
        self.assertEqual(page.status_code, 200)
        self.assertIn("Забыли пароль?", page.content.decode())
        with self.assertRaises(CommandError):
            call_command("set_magicscore_pro_access", "--username", "command-admin",
                         "--email", "wrong@example.com", "--revoke", "--apply")
        self.assertEqual(ProductEntitlementService.for_user(admin).plan, PRO)
        self.assertIn("REVOKE COMPLETE", cmd("--revoke", "--apply"))
        self.assertEqual(ProductEntitlementService.for_user(admin).plan, "free")
        with self.assertRaises(CommandError):
            call_command("set_magicscore_pro_access", "--username", "existing-account",
                         "--email", "existing@example.com", "--grant", "--apply")

    @override_settings(MAILERS={
        "default": {"BACKEND": "django.core.mail.backends.locmem.EmailBackend"},
    })
    def test_reset_flow_single_use_and_non_enumerating(self):
        reset = reverse("web:password-reset")
        login = self.client.get(reverse("web:account-login"))
        self.assertContains(login, reverse("web:password-reset"))
        posted = self.client.post(reset, {"email": "Existing@example.com"})
        self.assertRedirects(posted, reverse("web:password-reset-done"))
        self.assertEqual(len(mail.outbox), 1)
        text = mail.outbox[0].body
        self.assertIn("magicscore", text.lower())
        match = re.search(
            r"/account/password-reset/confirm/[^/]+/[^/\s]+/", text,
        )
        self.assertIsNotNone(match)
        link = match.group(0)
        start = self.client.get(link)
        self.assertEqual(start.status_code, 302)
        self.assertIn("set-password", start["Location"])
        finished = self.client.post(start["Location"], {
            "new_password1": "NewStrongPassw0rd!2026",
            "new_password2": "NewStrongPassw0rd!2026",
        })
        self.assertRedirects(finished, reverse("web:password-reset-complete"))
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("NewStrongPassw0rd!2026"))
        used = self.client.get(link)
        self.assertContains(used, "Ссылка недействительна")
        # No account enumeration for unknown email; same confirmation page.
        unknown = self.client.post(reset, {"email": "nobody@magicscore.test"})
        self.assertRedirects(unknown, reverse("web:password-reset-done"))
        self.assertEqual(len(mail.outbox), 1)

    @override_settings(MAILERS={
        "default": {"BACKEND": "django.core.mail.backends.locmem.EmailBackend"},
    })
    def test_password_reset_email_throttle_is_not_existence_oracle(self):
        reset = reverse("web:password-reset")
        for address in ("Existing@example.com", " existing@EXAMPLE.com "):
            response = self.client.post(reset, {"email": address})
            self.assertRedirects(response, reverse("web:password-reset-done"))
        self.assertEqual(len(mail.outbox), 1)
