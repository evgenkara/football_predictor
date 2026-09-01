import ast
from pathlib import Path

from django.contrib.staticfiles import finders
from django.test import SimpleTestCase
from django.urls import resolve, reverse

import webapp.views


class MatchDetailServerContractTests(SimpleTestCase):
    def test_detail_route_renders_without_database_access(self):
        path = reverse("webapp:match-detail", kwargs={"match_id": 123})

        response = self.client.get(path)

        self.assertEqual(path, "/matches/123/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(resolve(path).view_name, "webapp:match-detail")
        self.assertTemplateUsed(response, "webapp/match_detail.html")

    def test_canonical_route_id_is_exposed_as_safe_json(self):
        response = self.client.get("/matches/123/")

        self.assertEqual(response.context["match_id"], 123)
        self.assertContains(
            response,
            '<script id="match-detail-id" type="application/json">123</script>',
            html=True,
        )

    def test_web_views_import_no_domain_prediction_or_collector_modules(self):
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


class MatchDetailTemplateContractTests(SimpleTestCase):
    def setUp(self):
        self.response = self.client.get("/matches/123/")

    def test_detail_root_header_and_back_control_exist(self):
        self.assertContains(self.response, 'id="match-detail"')
        self.assertContains(self.response, 'id="match-ready"')
        self.assertContains(self.response, 'id="match-home-team"')
        self.assertContains(self.response, 'id="match-away-team"')
        self.assertContains(self.response, 'id="match-score"')
        self.assertContains(self.response, 'id="match-kickoff"')
        self.assertContains(self.response, 'id="overview-match-id"')
        self.assertContains(self.response, 'id="back-to-matches"')
        self.assertContains(self.response, "Back to matches")

    def test_primary_states_can_be_represented(self):
        self.assertContains(self.response, 'id="match-loading"')
        self.assertContains(self.response, 'id="match-error"')
        self.assertContains(self.response, 'id="match-not-found"')
        self.assertContains(self.response, "Loading match…")
        self.assertContains(self.response, "Unable to load match.")
        self.assertContains(self.response, "Match not found.")
        self.assertContains(self.response, 'id="retry-match"')

    def test_statistics_section_has_independent_states(self):
        self.assertContains(self.response, 'id="statistics"')
        self.assertContains(self.response, 'id="statistics-rows"')
        self.assertContains(self.response, 'data-statistics-state="loading"')
        self.assertContains(self.response, 'data-statistics-state="unavailable"')
        self.assertContains(self.response, 'data-statistics-state="error"')
        self.assertContains(self.response, 'data-statistics-state="ready"')
        self.assertContains(self.response, "Statistics not available.")
        self.assertContains(self.response, 'id="retry-statistics"')

    def test_prediction_section_has_independent_states(self):
        self.assertContains(self.response, 'id="predictions"')
        self.assertContains(self.response, 'id="prediction-markets"')
        self.assertContains(self.response, 'data-predictions-state="loading"')
        self.assertContains(self.response, 'data-predictions-state="unavailable"')
        self.assertContains(self.response, 'data-predictions-state="error"')
        self.assertContains(self.response, 'data-predictions-state="ready"')
        self.assertContains(self.response, "No official Magicscore prediction available.")
        self.assertContains(self.response, 'id="retry-predictions"')

    def test_detail_page_loads_only_its_page_specific_module(self):
        detail_url = "/static/webapp/js/match-detail.js"

        self.assertContains(self.response, f'src="{detail_url}"')
        self.assertNotContains(self.response, 'src="/static/webapp/js/app.js"')


class MatchDetailStaticClientContractTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.api_source = Path(finders.find("webapp/js/api.js")).read_text(encoding="utf-8")
        cls.detail_source = Path(finders.find("webapp/js/match-detail.js")).read_text(
            encoding="utf-8",
        )

    def test_api_client_uses_three_canonical_match_paths(self):
        self.assertIn("export function getMatch(id", self.api_source)
        self.assertIn("export function getMatchStatistics(id", self.api_source)
        self.assertIn("export function getMatchPredictions(id", self.api_source)
        self.assertIn('canonicalMatchPath(id, "statistics/")', self.api_source)
        self.assertIn('canonicalMatchPath(id, "predictions/")', self.api_source)
        self.assertIn("Number.isSafeInteger(canonicalId)", self.api_source)

    def test_secondary_requests_are_concurrent_and_independent(self):
        self.assertIn("Promise.allSettled", self.detail_source)
        self.assertIn("loadStatistics(match, generation)", self.detail_source)
        self.assertIn("loadPredictions(match, generation)", self.detail_source)
        self.assertIn('setSectionState("statistics", "error")', self.detail_source)
        self.assertIn('setSectionState("predictions", "error")', self.detail_source)

    def test_not_found_is_distinct_and_stops_before_secondary_loads(self):
        self.assertIn("error.status === 404", self.detail_source)
        self.assertIn('setPrimaryState("not-found")', self.detail_source)
        self.assertLess(
            self.detail_source.index("await getMatch(matchId"),
            self.detail_source.index("Promise.allSettled"),
        )

    def test_stale_retries_are_abortable_and_generation_guarded(self):
        self.assertIn("new AbortController()", self.detail_source)
        self.assertIn("primaryGeneration", self.detail_source)
        self.assertIn("statisticsGeneration", self.detail_source)
        self.assertIn("predictionsGeneration", self.detail_source)
        self.assertIn("generation !== primaryGeneration", self.detail_source)

    def test_api_strings_use_safe_dom_rendering(self):
        self.assertIn("document.createElement", self.detail_source)
        self.assertIn("element.textContent = text", self.detail_source)
        self.assertIn("replaceChildren", self.detail_source)
        self.assertNotIn("innerHTML", self.detail_source)

    def test_null_statistics_are_preserved_as_unavailable(self):
        self.assertIn('return "—";', self.detail_source)
        self.assertIn("numericValue === null", self.detail_source)
        self.assertNotIn("value || 0", self.detail_source)
        self.assertNotIn("value ?? 0", self.detail_source)

    def test_probability_conversion_is_presentation_only(self):
        self.assertIn("probability * 100", self.detail_source)
        self.assertIn("percentageFormatter.format", self.detail_source)
        self.assertNotIn("confidence", self.detail_source.lower())

    def test_partial_markets_are_rendered_by_existing_namespace_only(self):
        for namespace in (
            "match_result",
            "total_goals",
            "both_teams_to_score",
            "team_totals",
        ):
            self.assertIn(namespace, self.detail_source)
        self.assertIn("if (!result", self.detail_source)
        self.assertIn("if (!lines", self.detail_source)

    def test_client_has_no_provider_url_or_execution_code(self):
        combined = f"{self.api_source}\n{self.detail_source}".lower()
        for forbidden in (
            "api-football.com",
            "sofascore.com",
            "oddspapi",
            "poissonpredictor",
            "dixon-coles",
            "predictionpublication.objects",
            "predictionsnapshot.objects",
        ):
            self.assertNotIn(forbidden, combined)

    def test_detail_uses_one_request_function_per_resource(self):
        self.assertEqual(self.detail_source.count("await getMatch(matchId"), 1)
        self.assertEqual(self.detail_source.count("await getMatchStatistics(match.id"), 1)
        self.assertEqual(self.detail_source.count("await getMatchPredictions(match.id"), 1)
