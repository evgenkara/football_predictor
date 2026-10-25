"""Read-only RAW widening tests: one exact event/bookmaker semantics contract."""
import unittest
from datetime import datetime, timezone

from predictions.services.model_arena.market_first_snapshot_quotes_v1 import (
    snapshot_quotes, parse_selection, market_type,
)

AT = datetime(2026, 10, 25, 8, tzinfo=timezone.utc)


def fixture(bets):
    return {
        "id": 15, "match_id": 500, "available": True,
        "kickoff": datetime(2026, 10, 26, 19, tzinfo=timezone.utc),
        "captured_at": AT, "source_updated_at": AT,
        "raw_data": {"pages": [{"response": [{
            "bookmakers": [{"id": 31, "name": "ExampleBook", "bets": bets}]
        }]}]},
    }


def bet(bid, name, values):
    return {"id": bid, "name": name, "values": [
        {"value": x, "odd": str(y)} for x, y in values
    ]}


class SnapshotPriceTests(unittest.TestCase):
    def test_all_1x2_dc_goal_lines_ah_and_team_totals(self):
        bets = [
            bet(1, "Match Winner", [("Home", 2.5), ("Draw", 3.1), ("Away", 3.0)]),
            bet(12, "Double Chance", [("Home/Draw", 1.3), ("Draw/Away", 1.5),
                                      ("Home/Away", 1.6)]),
            bet(5, "Goals Over/Under", [("Over 2.25", 1.9), ("Under 2.25", 2.0),
                                        ("Over 3.5", 2.7), ("Under 3.5", 1.5)]),
            bet(4, "Asian Handicap", [("Home -1.25", 2.7),
                                       ("Away -1.25", 1.5)]),
            bet(16, "Home Team Goals Over/Under",
                [("Over 1.5", 1.7), ("Under 1.5", 2.3)]),
            bet(17, "Away Team Goals Over/Under",
                [("Over 0.5", 1.45), ("Under 0.5", 2.85)]),
            bet(8, "Both Teams Score", [("Yes", 1.7), ("No", 2.05)]),
        ]
        rows, bad = snapshot_quotes(fixture(bets))
        self.assertEqual(len(rows), 3+3+4+2+2+2+2)
        self.assertEqual({x["market_family"] for x in rows}, {
            "RESULT_1X2", "DOUBLE_CHANCE", "TOTALS", "ASIAN_HANDICAP",
            "TEAM_TOTAL", "BTTS",
        })
        ah = [x for x in rows if x["market_family"] == "ASIAN_HANDICAP"]
        self.assertEqual(len(ah), 2)
        self.assertEqual({x["line"] for x in ah}, {-1.25})
        self.assertEqual({x["selection"] for x in ah}, {"HOME", "AWAY"})
        team = [x for x in rows if x["market_family"] == "TEAM_TOTAL"]
        self.assertEqual({x["team_scope"] for x in team}, {"HOME", "AWAY"})
        self.assertTrue(all(x["source_snapshot_key"] == "api_football:15" for x in rows))
        self.assertEqual(bad, {})

    def test_no_partials_fake_lines_or_ambiguous_handicap_signs(self):
        bets = [
            bet(1, "Match Winner", [("Home", 2.1), ("Draw", 3.2)]),
            bet(4, "Asian Handicap", [("Home -1.25", 1.9), ("Away +1.25", 1.9)]),
            bet(5, "Goals Over/Under", [("Over 2.3", 2.0), ("Under 2.3", 1.9)]),
            bet(11, "Unknown", [("Home", 1.5), ("Away", 1.5)]),
        ]
        rows, bad = snapshot_quotes(fixture(bets))
        self.assertEqual(rows, [])
        self.assertGreaterEqual(bad["incomplete_bookmaker_market"], 2)
        self.assertGreaterEqual(bad["unsupported_bet_type"], 1)

    def test_reject_spurious_betting_markets(self):
        self.assertIsNone(market_type({"name": "Handicap Result"}))
        self.assertIsNone(market_type({"name": "Correct Score"}))
        self.assertIsNone(parse_selection("TEAM_TOTAL", "Goal 2+"))
        self.assertIsNone(parse_selection("ASIAN_HANDICAP", "Away (+2)"))

    def test_structural_wrapper_and_suspended_price(self):
        data = fixture([bet(8, "Both Teams Score", [("Yes", 2.0), ("No", 2.1)])])
        data["raw_data"] = {
            "response": {"bookmakers": [{"name": "B", "bets": [{
                "id": 8, "name": "Both Teams Score", "values": [
                    {"value": "Yes", "odd": 2.0, "suspended": True},
                    {"value": "No", "odd": 2.1},
                ]
            }]}]}
        }
        rows, issues = snapshot_quotes(data)
        self.assertEqual(rows, [])
        self.assertEqual(issues["incomplete_bookmaker_market"], 1)


if __name__ == "__main__":
    unittest.main()
