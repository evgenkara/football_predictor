"""Staging HTTP settings backed by the shared production quota ledger.

The database credentials must belong to a PostgreSQL role which can mutate
only the provider quota runtime tables.  Runtime code verifies those grants
before reserving a request; this module intentionally has no SQLite fallback.
"""

import os

from .settings import *  # noqa: F403


if DATABASES["default"]["ENGINE"] != "django.db.backends.postgresql":  # noqa: F405
    raise RuntimeError("shared provider quota ledger requires PostgreSQL")

if os.environ.get("PROVIDER_REQUIRE_SHARED_QUOTA") != "1":
    raise RuntimeError("PROVIDER_REQUIRE_SHARED_QUOTA=1 is required")
