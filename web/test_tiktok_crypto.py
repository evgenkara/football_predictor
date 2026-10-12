from cryptography.fernet import Fernet
from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase, override_settings

from web.services.tiktok_crypto import (
    TikTokCredentialCryptoError,
    decrypt_secret,
    encrypt_secret,
)


class TikTokCryptoTests(SimpleTestCase):
    def setUp(self):
        self.key = Fernet.generate_key().decode("ascii")

    def test_encrypt_decrypt_round_trip(self):
        with override_settings(
            TIKTOK_TOKEN_ENCRYPTION_KEYS=[self.key]
        ):
            plaintext = "access-token-super-secret"

            encrypted = encrypt_secret(plaintext)

            self.assertNotEqual(
                encrypted,
                plaintext,
            )
            self.assertNotIn(
                plaintext,
                encrypted,
            )
            self.assertEqual(
                decrypt_secret(encrypted),
                plaintext,
            )

    def test_wrong_key_cannot_decrypt(self):
        other_key = Fernet.generate_key().decode("ascii")

        with override_settings(
            TIKTOK_TOKEN_ENCRYPTION_KEYS=[self.key]
        ):
            encrypted = encrypt_secret(
                "refresh-token-super-secret"
            )

        with override_settings(
            TIKTOK_TOKEN_ENCRYPTION_KEYS=[other_key]
        ):
            with self.assertRaises(
                TikTokCredentialCryptoError
            ):
                decrypt_secret(encrypted)

    def test_old_key_can_decrypt_after_rotation(self):
        new_key = Fernet.generate_key().decode("ascii")

        with override_settings(
            TIKTOK_TOKEN_ENCRYPTION_KEYS=[self.key]
        ):
            encrypted = encrypt_secret(
                "token-before-rotation"
            )

        with override_settings(
            TIKTOK_TOKEN_ENCRYPTION_KEYS=[
                new_key,
                self.key,
            ]
        ):
            self.assertEqual(
                decrypt_secret(encrypted),
                "token-before-rotation",
            )

    @override_settings(
        TIKTOK_TOKEN_ENCRYPTION_KEYS=[]
    )
    def test_missing_key_is_rejected(self):
        with self.assertRaises(
            ImproperlyConfigured
        ):
            encrypt_secret("secret")
