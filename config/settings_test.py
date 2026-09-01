"""TEST-ONLY Django settings for deterministic, isolated test runs.

These settings must never be used to run collectors or production services.
"""

import os


# ``config.settings`` requires these values while it is imported. Override them
# before that import so neither a local .env nor production credentials are
# needed by the safe test environment.
os.environ["DJANGO_SECRET_KEY"] = "test-only-not-a-real-secret"
os.environ["DB_NAME"] = "test-only-unused"
os.environ["DB_USER"] = "test-only-unused"
os.environ["DB_PASSWORD"] = "test-only-unused"
os.environ["DB_HOST"] = "test-only-unused"
os.environ["DB_PORT"] = "5432"

from .settings import *  # noqa: E402,F403


TEST_ONLY = True
DEBUG = False

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": ":memory:",
    }
}

MAILERS = {
    "default": {
        "BACKEND": "django.core.mail.backends.locmem.EmailBackend",
    },
}
