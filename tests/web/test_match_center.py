import ast
import re
from pathlib import Path

from django.contrib.staticfiles import finders
from django.test import SimpleTestCase
from django.urls import resolve, reverse

import webapp.views


class MatchCenterServerContractTests(SimpleTestCase):
    def test_root_match_center_renders_without_database_access(self):
        response = self.client.get("/")

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "webapp/app.html")

    def test_match_detail_placeholder_is_orm_free_and_uses_canonical_route_id(self):
        path = reverse("webapp:match-detail", kwargs={"match_id": 123})

        response = self.client.get(path)

        self.assertEqual(path, "/matches/123/")
        self.assertEqual(resolve(path).view_name, "webapp:match-detail")
        self.assertTemplateUsed(response, "webapp/match_detail_placeholder.html")
        self.assertContains(response, "Canonical match 123")
        self.assertContains(response, "FP-011")

    def test_web_views_import_no_domain_or_provider_modules(self):
        tree = ast.parse(Path(webapp.views.__file__).read_text(encoding="utf-8"))
        imported_roots = set()

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported_roots.update(alias.name.split(".", 1)[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported_roots.add(node.module.split(".", 1)[0])

        self.assertTrue(
            imported_roots.isdisjoint({"football", "predictions", "data_collector"}),
        )


class MatchCenterTemplateContractTests(SimpleTestCase):
    def test_template_contains_date_navigation_and_match_center(self):
        response = self.client.get("/")

        self.assertContains(response, 'id="match-center"')
        self.assertContains(response, 'id="selected-date-label"')
        self.assertContains(response, 'id="match-date"')
        self.assertContains(response, 'data-date-action="previous"')
        self.assertContains(response, 'data-date-action="today"')
        self.assertContains(response, 'data-date-action="next"')

    def test_template_contains_loading_error_empty_and_ready_states(self):
        response = self.client.get("/")

        for state_id in ("page-loading", "page-error", "page-empty", "page-ready"):
            self.assertContains(response, f'id="{state_id}"')
        self.assertContains(response, 'id="retry-matches"')
        self.assertContains(response, 'id="match-groups"')

    def test_match_center_modules_are_local_static_assets(self):
        app_source = Path(finders.find("webapp/js/app.js")).read_text(encoding="utf-8")

        self.assertIsNotNone(finders.find("webapp/js/matches.js"))
        self.assertIn('from "./matches.js"', app_source)
        self.assertNotIn("http://", app_source)
        self.assertNotIn("https://", app_source)


class MatchCenterStaticJavascriptContractTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.api_source = Path(finders.find("webapp/js/api.js")).read_text(encoding="utf-8")
        cls.matches_source = Path(finders.find("webapp/js/matches.js")).read_text(
            encoding="utf-8",
        )

    def test_match_client_uses_canonical_date_and_page_parameters(self):
        self.assertIn("export function getMatches", self.api_source)
        self.assertIn("URLSearchParams", self.api_source)
        self.assertIn("date,", self.api_source)
        self.assertIn("page: String(page)", self.api_source)
        self.assertIn("page_size: String(pageSize)", self.api_source)
        self.assertIn("matches/?", self.api_source)

    def test_page_size_is_capped_at_backend_maximum(self):
        page_size_match = re.search(r"const PAGE_SIZE = (\d+);", self.matches_source)

        self.assertIsNotNone(page_size_match)
        self.assertLessEqual(int(page_size_match.group(1)), 100)
        self.assertIn("payload.next === null", self.matches_source)
        self.assertIn("page > expectedPages", self.matches_source)

    def test_stale_requests_have_cancellation_and_generation_protection(self):
        self.assertIn("new AbortController()", self.matches_source)
        self.assertIn("requestGeneration", self.matches_source)
        self.assertIn("generation !== requestGeneration", self.matches_source)

    def test_api_names_are_rendered_with_safe_dom_methods(self):
        self.assertIn("document.createElement", self.matches_source)
        self.assertIn("element.textContent = text", self.matches_source)
        self.assertIn("replaceChildren", self.matches_source)
        self.assertNotIn("innerHTML", self.matches_source)

    def test_list_code_has_no_provider_prediction_or_statistics_requests(self):
        combined_source = f"{self.api_source}\n{self.matches_source}"
        forbidden_fragments = (
            "api-football.com",
            "sofascore.com",
            "oddspapi",
            "predictions/",
            "statistics/",
        )

        for fragment in forbidden_fragments:
            self.assertNotIn(fragment, combined_source.lower())

    def test_match_cards_use_canonical_future_detail_route(self):
        self.assertIn(
            'card.href = `/matches/${encodeURIComponent(String(match.id))}/`',
            self.matches_source,
        )

    def test_utc_selection_and_local_kickoff_formatting_are_explicit(self):
        self.assertIn('timeZone: "UTC"', self.matches_source)
        self.assertIn("setUTCDate", self.matches_source)
        self.assertIn("kickoffFormatter.format(date)", self.matches_source)
