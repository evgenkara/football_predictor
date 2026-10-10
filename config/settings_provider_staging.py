"""Isolated settings for provider launch acceptance.

This module deliberately replaces the production database and RAW root.  It
may import normal application settings, but no staging command can connect to
the production PostgreSQL database through this settings module.
"""

import os
from pathlib import Path

from .settings import *  # noqa: F403


STAGING_ROOT = Path(os.environ["PROVIDER_TEST_STAGING_ROOT"]).resolve()
STAGING_ROOT.mkdir(parents=True, exist_ok=True)

DATABASES = {  # noqa: F405
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": STAGING_ROOT / "provider_acceptance.sqlite3",
    },
}

PROVIDER_RAW_ROOT = str(STAGING_ROOT / "provider_raw")
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
