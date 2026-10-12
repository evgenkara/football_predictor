"""Offline, synthetic tests for corrected paired xG recognition."""
import unittest
from lfa_p24_xg_reaudit import (
    label_key, is_xg_label, number, unique_or_none,
    lfa_xg, api_xg, totals_for,
)


def lfa(home="0.78", away="1.32", label="Expected Goals (xG)"):
    return {"data": {"stats": [{"label": label, "home": home, "away": away}]}}


def api(h="0.86", a="1.38", label="expected_goals"):
    return {"response": [
        {"team": {"id": 180}, "statistics": [{"type": label, "value": h}]},
        {"team": {"id": 745}, "statistics": [{"type": label, "value": a}]},
    ], "results": 2, "errors": []}


class CorrectedXGTests(unittest.TestCase):
    def test_real_lfa_label(self):
        self.assertEqual(lfa_xg(lfa())["values"], [0.78, 1.32])

    def test_api_label(self):
        self.assertEqual(api_xg(api(), 180, 745)["values"], [0.86, 1.38])

    def test_xg_misspelling_no_false_goals(self):
        for s in ("Goal Kicks", "Goals", "Shots on Goal", "Big Chances", "Expected Goals On Target"):
            self.assertFalse(is_xg_label(s))

    def test_alt_synonyms(self):
        for s in ("xG", "expected_goals", "Expected Goals", "Expected Goals (xG)"):
            self.assertTrue(is_xg_label(s))

    def test_decimal_comma(self):
        self.assertEqual(number("1,25"), 1.25)

    def test_zero_is_valid(self):
        self.assertEqual(lfa_xg(lfa(0, "0"))["values"], [0.0, 0.0])

    def test_null_is_not_zero(self):
        self.assertIn("INCOMPLETE", lfa_xg(lfa(None, "1.2"))["status"])

    def test_inf_and_boolean_invalid(self):
        self.assertIsNone(number(float("inf")))
        self.assertIsNone(number(True))

    def test_duplicate_equal(self):
        self.assertEqual(unique_or_none([1.0, 1.0]), (1.0, "OK"))

    def test_duplicate_conflicting_quarantine(self):
        doc = lfa()
        doc["data"]["stats"].append({"label": "xG", "home": "0.99", "away": "1.32"})
        self.assertIn("CONFLICTING", lfa_xg(doc)["status"])

    def test_api_blocks_reversed(self):
        p = api()
        p["response"].reverse()
        self.assertEqual(api_xg(p, 180, 745)["values"], [0.86, 1.38])

    def test_team_mismatch(self):
        self.assertEqual(api_xg(api(), 999, 745)["status"], "TEAM_MISMATCH")

    def test_api_empty(self):
        self.assertEqual(api_xg({"response": [], "results": 0, "errors": []}, 180, 745)["status"], "CONFIRMED_EMPTY")

    def test_empty_lfa(self):
        self.assertEqual(lfa_xg({"data": {"stats": []}})["status"], "MISSING")

    def test_real_p23_differences(self):
        a = lfa_xg(lfa())["values"]
        b = api_xg(api(), 180, 745)["values"]
        self.assertEqual([round(x-y, 2) for x,y in zip(a,b)], [-0.08,-0.06])

    def test_summary_counts(self):
        rows=[{"wave":"P21","lfa":lfa_xg(lfa()),"api":api_xg(api(),180,745),
               "lfa_minus_api":[-0.08,-0.06]}]
        result,metrics,labels=totals_for(rows)
        self.assertEqual(result["BOTH_XG"],1)
        self.assertEqual(metrics["absolute_values_compared"],2)
        self.assertEqual(labels["Expected Goals (xG)"],1)


if __name__ == "__main__":
    unittest.main()
