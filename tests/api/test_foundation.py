import sys

from django.apps import apps
from django.conf import settings
from django.test import SimpleTestCase
from django.urls import resolve, reverse


class ApiFoundationTests(SimpleTestCase):
    databases = set()

    def test_api_initializes_with_safe_test_settings(self):
        self.assertEqual(settings.SETTINGS_MODULE, 'config.settings_test')
        self.assertTrue(settings.TEST_ONLY)
        self.assertTrue(apps.ready)
        self.assertTrue(apps.is_installed('rest_framework'))
        self.assertTrue(apps.is_installed('api'))

    def test_api_root_returns_expected_json(self):
        response = self.client.get('/api/v1/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers['Content-Type'], 'application/json')
        self.assertEqual(
            response.json(),
            {'name': 'Magicscore API', 'version': 'v1', 'status': 'ok'},
        )

    def test_health_returns_expected_json(self):
        response = self.client.get('/api/v1/health/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers['Content-Type'], 'application/json')
        self.assertEqual(
            response.json(),
            {
                'status': 'ok',
                'service': 'magicscore-api',
                'api_version': 'v1',
            },
        )

    def test_foundation_endpoints_do_not_import_provider_clients(self):
        self.client.get('/api/v1/')
        self.client.get('/api/v1/health/')
        provider_module_prefixes = (
            'data_collector.api_football',
            'data_collector.sofascore',
            'data_collector.oddspapi',
        )

        imported_provider_modules = [
            module_name
            for module_name in sys.modules
            if module_name.startswith(provider_module_prefixes)
        ]
        self.assertEqual(imported_provider_modules, [])

    def test_admin_route_remains_resolvable(self):
        match = resolve('/admin/')

        self.assertEqual(match.url_name, 'index')

    def test_invalid_api_path_returns_404(self):
        response = self.client.get('/api/v1/not-a-real-endpoint/')

        self.assertEqual(response.status_code, 404)

    def test_named_api_routes_resolve(self):
        self.assertEqual(reverse('api:v1:root'), '/api/v1/')
        self.assertEqual(reverse('api:v1:health'), '/api/v1/health/')
