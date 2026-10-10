from __future__ import annotations

import os

from django.conf import settings
from django.db import connection

from provider_data.services.quota import QuotaDenied


RUNTIME_WRITE_TABLES = frozenset({
    "provider_data_providerquotawindow",
    "provider_data_providerrequestreservation",
    "provider_data_providerquotadebit",
    "provider_data_providerrequestmetric",
})

RUNTIME_READ_TABLES = RUNTIME_WRITE_TABLES | frozenset({
    "provider_data_provider",
    "provider_data_providerendpoint",
    "provider_data_providerquotapolicy",
})


def assert_shared_quota_database() -> str:
    """Fail closed unless this is a least-privilege shared PostgreSQL role."""
    if getattr(settings, "PROVIDER_DISALLOW_INDEPENDENT_QUOTA", False):
        raise QuotaDenied("independent_quota_database_forbidden")
    if os.environ.get("PROVIDER_REQUIRE_SHARED_QUOTA") != "1":
        return "guard_not_requested"
    if connection.vendor != "postgresql":
        raise QuotaDenied("shared_quota_postgresql_required")
    expected_role = os.environ.get("PROVIDER_QUOTA_DB_ROLE", "").strip()
    if not expected_role:
        raise QuotaDenied("shared_quota_role_unconfigured")
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_user")
        current_role = cursor.fetchone()[0]
        if current_role != expected_role:
            raise QuotaDenied("shared_quota_role_mismatch")
        cursor.execute("SELECT tablename FROM pg_catalog.pg_tables WHERE schemaname = 'public'")
        unsafe = []
        for (table,) in cursor.fetchall():
            if table in RUNTIME_WRITE_TABLES:
                continue
            cursor.execute(
                "SELECT has_table_privilege(current_user, %s, 'INSERT,UPDATE,DELETE,TRUNCATE')",
                [f"public.{table}"],
            )
            if cursor.fetchone()[0]:
                unsafe.append(table)
        if unsafe:
            raise QuotaDenied("shared_quota_role_has_unsafe_writes")
        for table in sorted(RUNTIME_READ_TABLES):
            cursor.execute("SELECT has_table_privilege(current_user, %s, 'SELECT')", [f"public.{table}"])
            if not cursor.fetchone()[0]:
                raise QuotaDenied(f"shared_quota_role_missing_select:{table}")
        for table in sorted(RUNTIME_WRITE_TABLES):
            cursor.execute(
                "SELECT has_table_privilege(current_user, %s, 'INSERT,UPDATE')",
                [f"public.{table}"],
            )
            if not cursor.fetchone()[0]:
                raise QuotaDenied(f"shared_quota_role_missing_write:{table}")
    return current_role
