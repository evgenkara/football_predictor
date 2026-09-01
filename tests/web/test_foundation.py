import ast
from pathlib import Path

from django.conf import settings
from django.contrib.staticfiles import finders
from django.contrib.staticfiles.storage import staticfiles_storage
from django.test import SimpleTestCase
from django.urls import resolve, reverse

import webapp.views


class WebFoundationTests(SimpleTestCase):
    def test_root_renders_without_database_or_redirect(self):
        self.assertEqual(settings.SETTINGS_MODULE, "config.settings_test")
        self.assertEqual(
            settings.DATABASES["default"]["ENGINE"],
            "django.db.backends.sqlite3",
        )

        response = self.client.get("/")

        self.assertEqual(response.status_code, 200)
        self.assertNotIn("Location", response.headers)

    def test_root_uses_web_template_and_contains_shell_landmarks(self):
        response = self.client.get("/")

        self.assertTemplateUsed(response, "webapp/app.html")
        self.assertContains(response, "Magicscore")
        self.assertContains(response, '<main class="app-main" id="main-content">')

    def test_existing_and_web_routes_remain_resolvable(self):
        self.assertEqual(reverse("webapp:app"), "/")
        self.assertEqual(resolve("/").view_name, "webapp:app")
        self.assertEqual(resolve("/api/v1/").view_name, "api:v1:root")
        self.assertEqual(resolve("/admin/").url_name, "index")

    def test_templates_reference_local_static_assets(self):
        response = self.client.get("/")
        css_url = staticfiles_storage.url("webapp/css/app.css")
        js_url = staticfiles_storage.url("webapp/js/app.js")

        self.assertContains(response, f'href="{css_url}"')
        self.assertContains(response, f'src="{js_url}"')
        self.assertIsNotNone(finders.find("webapp/css/app.css"))
        self.assertIsNotNone(finders.find("webapp/js/app.js"))

    def test_web_view_imports_no_domain_or_provider_modules(self):
        source_path = Path(webapp.views.__file__)
        tree = ast.parse(source_path.read_text(encoding="utf-8"))
        imported_roots = set()

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported_roots.update(alias.name.split(".", 1)[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported_roots.add(node.module.split(".", 1)[0])

        forbidden_roots = {"football", "predictions", "data_collector"}
        self.assertTrue(imported_roots.isdisjoint(forbidden_roots))

    def test_health_client_uses_versioned_same_origin_api(self):
        api_source = Path(
            finders.find("webapp/js/api.js"),
        ).read_text(encoding="utf-8")

        self.assertIn('const API_ROOT = "/api/v1/";', api_source)
        self.assertIn('return apiGet("health/"', api_source)
        self.assertNotIn("http://", api_source)
        self.assertNotIn("https://", api_source)
