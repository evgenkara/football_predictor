"""Assertions for the isolated FP-001 test environment."""

import sys

from django.apps import apps
from django.conf import settings
from django.test import SimpleTestCase


class SafeEnvironmentTests(SimpleTestCase):
    databases = set()

    def test_django_initializes_with_test_settings(self):
        self.assertEqual(settings.SETTINGS_MODULE, "config.settings_test")
        self.assertTrue(settings.TEST_ONLY)
        self.assertTrue(apps.ready)
        self.assertEqual(settings.ROOT_URLCONF, "config.urls")

    def test_database_is_in_memory_sqlite(self):
        database = settings.DATABASES["default"]

        self.assertEqual(database["ENGINE"], "django.db.backends.sqlite3")
        self.assertIn(
            database["NAME"],
            (":memory:", "file:memorydb_default?mode=memory&cache=shared"),
        )
        self.assertNotIn("postgresql", database["ENGINE"])

    def test_database_configuration_has_no_production_credentials(self):
        database = settings.DATABASES["default"]

        for credential_key in ("HOST", "PORT", "USER", "PASSWORD"):
            self.assertFalse(database.get(credential_key))

    def test_external_provider_clients_are_not_imported(self):
        provider_module_prefixes = (
            "data_collector.api_football",
            "data_collector.sofascore",
            "data_collector.oddspapi",
        )

        imported_provider_modules = [
            module_name
            for module_name in sys.modules
            if module_name.startswith(provider_module_prefixes)
        ]
        self.assertEqual(imported_provider_modules, [])

    def test_email_uses_in_memory_backend(self):
        self.assertEqual(
            settings.MAILERS["default"]["BACKEND"],
            "django.core.mail.backends.locmem.EmailBackend",
        )
