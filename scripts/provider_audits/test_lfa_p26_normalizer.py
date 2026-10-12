"""DB-free P26 normalizer tests (uses a minimal contract stub outside Django)."""
import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent


class NormalizationOutput:
    def __init__(self, stats=None, conflicts=None, source_types=None):
        self.stats = stats or {}
        self.conflicts = conflicts or {}
        self.source_types = source_types or {}


# In the real Magicscore repo, provider_data.normalizers.base supplies this class.
# Local contract stub avoids requiring Django in the artifact check environment.
package = types.ModuleType("provider_data")
package.__path__ = []
normalizers = types.ModuleType("provider_data.normalizers")
normalizers.__path__ = []
base = types.ModuleType("provider_data.normalizers.base")
base.NormalizationOutput = NormalizationOutput
with patch.dict(sys.modules, {"provider_data": package,
                              "provider_data.normalizers": normalizers,
                              "provider_data.normalizers.base": base}):
    spec = importlib.util.spec_from_file_location("lfa_p26_test_module", HERE / "lfa_p26_normalizer.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)


def raw(stats, date="2026-10-09 12:00:00", stale=False):
    return {"data": {"match_id": "abc123456789", "match_date": date,
                     "stale": stale,
                     "header": {"home": {"id": "H1"}, "away": {"id": "A1"}},
                     "stats": stats}}


def s(label, home, away):
    return {"label": label, "home": home, "away": away}


class Tests(unittest.TestCase):
    def test_core_and_xg(self):
        output = m.normalize_statistics(raw([
            s("Total Shots", "13", "16"), s("Shots on Target", "4", "3"),
            s("Corners", "7", "8"), s("Possession", "54", "46"),
            s("Expected Goals (xG)", "0.78", "1.32")]))
        self.assertEqual(output.stats["home_shots"], 13)
        self.assertEqual(output.stats["away_shots_on_goal"], 3)
        self.assertEqual(output.stats["home_xg"], .78)
        self.assertEqual(output.source_types["xg"]["provider_labels"], ["Expected Goals (xG)"])
        self.assertEqual(output.conflicts, {})

    def test_zero_is_not_missing(self):
        o = m.normalize_statistics(raw([s("Total Shots", 0, 0)]))
        self.assertEqual(o.stats["home_shots"], 0)

    def test_zero_zero_xg_quarantine(self):
        o = m.normalize_statistics(raw([s("Expected Goals (xG)", "0.0", "0.0")]))
        self.assertNotIn("home_xg", o.stats)
        self.assertEqual(o.conflicts["xg"]["reason"], "XG_ZERO_ZERO_PLACEHOLDER_POSSIBLE")

    def test_duplicate_conflict(self):
        o = m.normalize_statistics(raw([s("Corners", "7", "8"), s("Corner Kicks", "6", "8")]))
        self.assertNotIn("home_corners", o.stats)
        self.assertEqual(o.conflicts["corners"]["reason"], "DUPLICATE_DISAGREEMENT")

    def test_duplicate_identical(self):
        o = m.normalize_statistics(raw([s("Corners", "7", "8"), s("Corner Kicks", "7", "8")]))
        self.assertEqual(o.stats["home_corners"], 7)

    def test_invalid_fractional_shots(self):
        o = m.normalize_statistics(raw([s("Total Shots", "1.5", "2")]))
        self.assertIn("shots", o.conflicts)
        self.assertNotIn("home_shots", o.stats)

    def test_incomplete_pair(self):
        o = m.normalize_statistics(raw([s("Total Shots", None, 1)]))
        self.assertIn("shots", o.conflicts)
        self.assertEqual(o.stats, {})

    def test_out_of_range_possession(self):
        o = m.normalize_statistics(raw([s("Possession", "54%", "35%")]))
        self.assertEqual(o.conflicts["possession"]["reason"], "POSSESSION_NOT_COMPLEMENTARY")

    def test_shots_on_goal_more_than_shots(self):
        o = m.normalize_statistics(raw([s("Total Shots", 2, 2), s("Shots on Target", 3, 1)]))
        self.assertNotIn("home_shots_on_goal", o.stats)
        self.assertIn("shots_on_goal", o.conflicts)

    def test_unstale_required(self):
        self.assertEqual(m.normalize_statistics(raw([s("Corners", 1, 2)], stale=True)).stats, {})

    def test_invalid_team_id(self):
        x = raw([s("Corners", 1, 2)])
        x["data"]["header"]["away"]["id"] = "H1"
        self.assertEqual(m.normalize_statistics(x).stats, {})

    def test_invalid_date(self):
        self.assertEqual(m.normalize_statistics(raw([s("Corners", 1, 2)], date="notadate")).stats, {})

    def test_identity_missing(self):
        x = raw([s("Corners", 1, 2)])
        del x["data"]["match_id"]
        self.assertEqual(m.normalize_statistics(x).stats, {})

    def test_nan_rejected(self):
        o = m.normalize_statistics(raw([s("Total Shots", "nan", 1)]))
        self.assertNotIn("home_shots", o.stats)

    def test_xg_alias_case(self):
        o = m.normalize_statistics(raw([s("expected_goals", "0.3", "0.4")]))
        self.assertEqual(o.stats["away_xg"], .4)

    def test_naive_utc_provisional(self):
        o = m.normalize_statistics(raw([s("Corners", 1, 2)]))
        self.assertEqual(o.source_types["corners"]["kickoff_timezone"], "UTC_PROVISIONAL")


if __name__ == "__main__":
    unittest.main()
