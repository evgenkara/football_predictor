"""BSD source preservation, causality and merge eligibility (no provider HTTP)."""
from __future__ import annotations

import os
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
import django
django.setup()

from provider_data.normalizers.bsd_football import (
    normalize_stats, normalize_lineups, index_payload,
)
from provider_data.services.bsd_identity import strict_bsd_identity
from provider_data.services.bsd_live_collection import gap_candidates
from provider_data.services.verified_live_scores import extract_scores


class BSDNormalizationTests(unittest.TestCase):
    def test_all_nested_raw_fields_are_discoverable(self):
        payload = {"stats": {"home": {"big_chances": 4}}, "shotmap": [
            {"pos": {"x": 77.1, "y": 33.2}, "xg": 0.2},
        ], "momentum": [{"m": 1, "v": 2}]}
        paths = index_payload(payload)
        for field in ("stats.home.big_chances", "shotmap[].pos.x",
                      "shotmap[].xg", "momentum[].v"):
            self.assertIn(field, paths)

    def test_stats_normalize_without_fabricating_missing_fields(self):
        payload = {
            "xg_estimated": True,
            "stats": {
                "home": {"ball_possession": 53, "total_shots": 8,
                         "shots_on_target": None, "xg": {"actual": 0.87,
                                                          "estimated": True},
                         "big_chances": 3},
                "away": {"ball_possession": 47, "total_shots": 5,
                         "shots_on_target": 2, "xg": {"actual": 0.42,
                                                       "estimated": False},
                         "big_chances": 1},
            },
            "shotmap": [{"xg": 0.5, "xg_estimated": True}],
            "average_positions": {"home": [{"id": 11, "x": 64}]},
            "xg_per_minute": [{"m": 23, "cum_home": 0.5}],
        }
        data = normalize_stats(payload)
        self.assertEqual(data["stats"]["home_shots"], 8)
        self.assertEqual(data["stats"]["away_possession"], 47.0)
        self.assertNotIn("home_shots_on_goal", data["stats"])
        self.assertNotIn("away_shots_on_goal", data["stats"])
        self.assertNotIn("home_xg", data["stats"])  # estimated, not measured
        self.assertEqual(data["stats"]["away_xg"], 0.42)
        self.assertEqual(data["metadata"]["xg_provenance"]["home"]["estimated"], True)
        self.assertIn("stats.home.big_chances", data["metadata"]["raw_field_paths"])
        self.assertIn("shotmap[].xg_estimated", data["metadata"]["raw_field_paths"])
        self.assertEqual(data["metadata"]["shotmap_rows"], 1)
        self.assertFalse(data["is_complete"])

    def test_lineups_predicted_are_never_promoted(self):
        payload = {"lineup_status": "predicted", "beta": True,
                   "lineups": {"home": {"players": [{"name": "A"}]}}}
        data = normalize_lineups(payload)
        self.assertEqual(data["players"], [])
        self.assertFalse(data["is_complete"])
        self.assertIn("lineups.home.players[].name",
                      data["metadata"]["raw_field_paths"])

    def test_confirmed_lineups_keep_every_player_attribute_in_metadata(self):
        player = lambda i: {"id": i, "name": f"Player {i}", "captain": i == 1,
                            "unexpected_api_field": "preserve", "number": i}
        payload = {
            "lineup_status": "confirmed", "beta": False,
            "lineups": {
                "home": {"formation": "4-4-2", "players": [player(i) for i in range(1, 12)],
                         "substitutes": [player(21)]},
                "away": {"formation": "4-3-3", "players": [player(i) for i in range(31,42)],
                         "substitutes": []},
            },
        }
        result = normalize_lineups(payload)
        self.assertTrue(result["is_complete"])
        self.assertEqual(len(result["players"]), 23)
        self.assertTrue(result["players"][0]["metadata"]["source_row"]["captain"])
        self.assertEqual(result["players"][0]["metadata"]["source_row"]["unexpected_api_field"],
                         "preserve")


class BSDLiveTests(unittest.TestCase):
    def test_live_board_regulation_score_and_duplicates(self):
        rows = [
            {"id": 12, "status": "live", "home_score": 2, "away_score": 0,
             "extra_time_score": {"home": 1, "away": 0}},
            {"id": 22, "status": "finished", "home_score": 3, "away_score": 1},
            {"id": 33, "status": "live", "home_score": None, "away_score": 0},
            {"id": 44, "status": "live", "home_score": 0, "away_score": 1},
            {"id": 44, "status": "live", "home_score": 0, "away_score": 2},
        ]
        self.assertEqual(extract_scores("bsd_football", {"results": rows}),
                         {"12": (2, 0)})

    def test_strict_identity_rejects_reversed_teams(self):
        t1 = SimpleNamespace(name="Atlético Club")
        t2 = SimpleNamespace(name="Milan")
        kickoff = datetime(2026, 10, 12, 18, tzinfo=timezone.utc)
        match = SimpleNamespace(home_team_id=1, away_team_id=2,
                                home_team=t1, away_team=t2,
                                start_timestamp=kickoff)
        link = SimpleNamespace(
            match=match, is_safe=True, external_match_id="55",
            external_home_team_id="1", external_away_team_id="2",
            external_home_name="Atletico Club", external_away_name="Milan",
            source_kickoff=kickoff + timedelta(seconds=30),
        )
        self.assertTrue(strict_bsd_identity(link))
        link.external_home_name, link.external_away_name = (
            link.external_away_name, link.external_home_name)
        self.assertFalse(strict_bsd_identity(link))

    def test_missing_primary_stats_selected_without_duplicate_poll(self):
        now = datetime(2026, 10, 12, 20, tzinfo=timezone.utc)
        kickoff = now - timedelta(minutes=15)
        match = SimpleNamespace(pk=9, start_timestamp=kickoff, status="live")
        link = SimpleNamespace(match=match, source_kickoff=kickoff,
                               external_match_id="77")
        fresh = {(9, "statistics"): (now - timedelta(minutes=1),
                                    {"response": [{"team": {"id": 1}}]})}
        self.assertEqual(gap_candidates([link], fresh, set(), now=now)[0][5],
                         "lineups")
        stale = {(9, "statistics"): (now - timedelta(minutes=30),
                                    {"response": [{"team": {"id": 1}}]})}
        self.assertEqual(gap_candidates([link], stale, set(), now=now)[0][5],
                         "stats")
        self.assertEqual(
            gap_candidates([link], stale, {("77", "team_match_stats"),
                                           ("77", "lineups"),
                                           ("77", "events")}, now=now),
            [],
        )


if __name__ == "__main__":
    unittest.main()
