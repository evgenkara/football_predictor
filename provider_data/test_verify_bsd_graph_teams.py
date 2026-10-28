"""Regression tests for strict BSD graph + independent catalog gate."""
from datetime import datetime, timezone
from django.test import SimpleTestCase
from unittest.mock import patch, MagicMock
from provider_data.management.commands.verify_bsd_graph_teams import parse_event, independent_anchor_proof, saved_api_native_team_facts


class VerifiedGraphGateTests(SimpleTestCase):
    def test_only_explicit_finished_scores(self):
        row = {"external_id": "101", "evidence": {
            "status": "finished", "home_team_id": "20", "away_team_id": "21",
            "kickoff": "2026-10-01T12:00:00+00:00",
            "home_score": 2, "away_score": 1}}
        result = parse_event(row)
        self.assertEqual(result["score"], (2, 1))
        self.assertEqual(result["id"], "101")

    def test_notstarted_is_not_final_score_evidence(self):
        row = {"external_id": "101", "evidence": {
            "status": "notstarted", "home_team_id": "20", "away_team_id": "21",
            "kickoff": "2026-10-01T12:00:00+00:00",
            "home_score": 2, "away_score": 1}}
        self.assertIsNone(parse_event(row))

    def test_missing_score_never_silently_zero(self):
        row = {"external_id": "101", "evidence": {
            "status": "finished", "home_team_id": "20", "away_team_id": "21",
            "kickoff": "2026-10-01T12:00:00+00:00",
            "home_score": None, "away_score": 1}}
        self.assertIsNone(parse_event(row))

    def test_same_native_opponents_not_a_match(self):
        row = {"external_id": "101", "evidence": {
            "status": "finished", "home_team_id": "20", "away_team_id": "20",
            "kickoff": "2026-10-01T12:00:00+00:00",
            "home_score": 1, "away_score": 1}}
        self.assertIsNone(parse_event(row))

    @patch("provider_data.management.commands.verify_bsd_graph_teams.ProviderEntityLink")
    def test_missing_catalog_row_does_not_promote(self, links):
        # The function resolves ContentType lazily; mock through the real module.
        with patch("django.contrib.contenttypes.models.ContentType.objects") as manager:
            manager.get_for_model.return_value.pk = 1
            links.objects.filter.return_value.first.return_value = None
            reason, evidence = independent_anchor_proof(MagicMock(), "23", 55)
            self.assertEqual(reason, "NO_BSD_TEAM_ROW")
            self.assertIsNone(evidence)

    @patch("provider_data.management.commands.verify_bsd_graph_teams.Provider")
    @patch("provider_data.management.commands.verify_bsd_graph_teams.ProviderArchiveEntityObservation")
    def test_saved_team_details_from_alternative_endpoint(self, obs, providers):
        providers.objects.filter.return_value.first.return_value = MagicMock()
        obs.objects.filter.return_value.order_by.return_value.values.return_value.__getitem__.return_value = [
            {"data":{"team":{"id":321,"name":"Club A","country":"Ukraine"}},
             "receipt__endpoint":"/teams/statistics"}]
        fact, reason = saved_api_native_team_facts("321")
        self.assertEqual(reason, "OK")
        self.assertEqual(fact["name"], "club a")
        self.assertEqual(fact["endpoints"], ["/teams/statistics"])

    @patch("provider_data.management.commands.verify_bsd_graph_teams.Provider")
    @patch("provider_data.management.commands.verify_bsd_graph_teams.ProviderArchiveEntityObservation")
    def test_wrong_native_team_id_rejected(self, obs, providers):
        providers.objects.filter.return_value.first.return_value = MagicMock()
        obs.objects.filter.return_value.order_by.return_value.values.return_value.__getitem__.return_value = [
            {"data":{"team":{"id":999,"name":"Wrong"}},
             "receipt__endpoint":"/players/squads"}]
        fact, reason = saved_api_native_team_facts("321")
        self.assertIsNone(fact)
        self.assertEqual(reason, "NO_API_NATIVE_TEAM_FACT")
