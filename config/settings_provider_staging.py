"""Isolated settings for provider launch acceptance excluding shared quotas.

This module deliberately replaces the production database and RAW root. GOAL
and OddsPapi coordinators reject it: quota-bearing staging collectors must use
``settings_provider_quota`` and the shared PostgreSQL control plane.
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
PROVIDER_DISALLOW_INDEPENDENT_QUOTA = True
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
