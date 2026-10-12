from __future__ import annotations

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured


TOKEN_PREFIX = "fernet:v1:"


class TikTokCredentialCryptoError(RuntimeError):
    """
    Raised when an encrypted TikTok credential cannot be decrypted safely.
    """


def _configured_keys() -> list[str]:
    keys = getattr(
        settings,
        "TIKTOK_TOKEN_ENCRYPTION_KEYS",
        [],
    )

    return [
        str(key).strip()
        for key in keys
        if str(key).strip()
    ]


def _build_cipher() -> MultiFernet:
    keys = _configured_keys()

    if not keys:
        raise ImproperlyConfigured(
            "TIKTOK_TOKEN_ENCRYPTION_KEYS is not configured."
        )

    fernets: list[Fernet] = []

    for index, key in enumerate(keys):
        try:
            fernets.append(
                Fernet(key.encode("ascii"))
            )
        except (ValueError, UnicodeEncodeError) as exc:
            raise ImproperlyConfigured(
                "Invalid Fernet key in "
                f"TIKTOK_TOKEN_ENCRYPTION_KEYS at index {index}."
            ) from exc

    return MultiFernet(fernets)


def encrypt_secret(value: str) -> str:
    """
    Encrypt a plaintext secret.

    Empty strings remain empty so optional OAuth fields can be represented
    without producing meaningless ciphertext.
    """

    if not value:
        return ""

    token = _build_cipher().encrypt(
        value.encode("utf-8")
    )

    return TOKEN_PREFIX + token.decode("ascii")


def decrypt_secret(value: str) -> str:
    """
    Decrypt a previously encrypted TikTok secret.
    """

    if not value:
        return ""

    if not value.startswith(TOKEN_PREFIX):
        raise TikTokCredentialCryptoError(
            "Unsupported TikTok credential ciphertext format."
        )

    encoded = value[len(TOKEN_PREFIX):]

    try:
        plaintext = _build_cipher().decrypt(
            encoded.encode("ascii")
        )
    except (
        InvalidToken,
        ValueError,
        UnicodeEncodeError,
    ) as exc:
        raise TikTokCredentialCryptoError(
            "Unable to decrypt TikTok credential."
        ) from exc

    return plaintext.decode("utf-8")
