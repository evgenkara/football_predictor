from cryptography.fernet import Fernet
from django.test import TestCase, override_settings

from web.models import TikTokAccountCredential


class TikTokAccountCredentialTests(TestCase):
    def setUp(self):
        self.key = Fernet.generate_key().decode("ascii")

        self.override = override_settings(
            TIKTOK_TOKEN_ENCRYPTION_KEYS=[self.key]
        )
        self.override.enable()

        self.addCleanup(
            self.override.disable
        )

    def test_tokens_are_not_stored_in_plaintext(self):
        credential = TikTokAccountCredential(
            integration_key="test-account"
        )

        credential.set_access_token(
            "PLAINTEXT_ACCESS_TOKEN"
        )
        credential.set_refresh_token(
            "PLAINTEXT_REFRESH_TOKEN"
        )

        credential.save()

        stored = TikTokAccountCredential.objects.get(
            pk=credential.pk
        )

        self.assertNotIn(
            "PLAINTEXT_ACCESS_TOKEN",
            stored.access_token_ciphertext,
        )
        self.assertNotIn(
            "PLAINTEXT_REFRESH_TOKEN",
            stored.refresh_token_ciphertext,
        )

        self.assertEqual(
            stored.get_access_token(),
            "PLAINTEXT_ACCESS_TOKEN",
        )
        self.assertEqual(
            stored.get_refresh_token(),
            "PLAINTEXT_REFRESH_TOKEN",
        )

    def test_string_representation_never_contains_token(self):
        credential = TikTokAccountCredential(
            integration_key="magicscore-primary",
            display_name="Magicscore",
        )

        credential.set_access_token(
            "SECRET_DO_NOT_DISPLAY"
        )

        self.assertEqual(
            str(credential),
            "Magicscore",
        )
        self.assertNotIn(
            "SECRET_DO_NOT_DISPLAY",
            repr(credential),
        )
