"""Regression tests for strict BSD graph + independent catalog gate."""
from datetime import datetime, timezone
from django.test import SimpleTestCase
from provider_data.management.commands.verify_bsd_graph_teams import parse_event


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
