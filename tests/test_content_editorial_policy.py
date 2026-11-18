"""Zero-database tests of the editorial whitelist and independent daily limits."""

import unittest

from content_engine.editorial_policy import (
    curated_tier, max_daily_videos, parse_extra_tiers, TIER_PRIORITY,
)


class EditorialCompetitionTests(unittest.TestCase):
    def test_leagues_are_exact_and_country_bound(self):
        self.assertEqual(curated_tier("Premier League", "England"), "A")
        self.assertEqual(curated_tier("La Liga", "ES"), "A")
        self.assertEqual(curated_tier("Premier League", "Ukraine"), "B")
        self.assertIsNone(curated_tier("Premier League", "Indonesia"))
        self.assertIsNone(curated_tier("Liga 3", "ID"))
        self.assertIsNone(curated_tier("Premier League U19", "GB"))
        self.assertIsNone(curated_tier("Serie B", "IT"))

    def test_international_identification_does_not_include_unknown_leagues(self):
        self.assertEqual(curated_tier("UEFA Champions League", "Europe"), "A")
        self.assertEqual(curated_tier("UEFA Europa League", "World"), "B")
        self.assertIsNone(curated_tier("Champions League", ""))
        self.assertIsNone(curated_tier("Copa Libertadores", "World"))

    def test_manual_ids_require_review_and_are_nonduplicated(self):
        self.assertEqual(parse_extra_tiers("A:12,13;B:22;C:34"), {
            12: "A", 13: "A", 22: "B", 34: "C",
        })
        for bad in ["A:3;B:3", "D:4", "A:0", "A:-4", "A:3,", "A: 1;"]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse_extra_tiers(bad)

    def test_nine_videos_is_cap_not_requirement(self):
        self.assertEqual(max_daily_videos(), {
            "youtube": 3, "facebook": 3, "instagram": 3,
        })
        self.assertEqual(sum(max_daily_videos().values()), 9)
        self.assertEqual(TIER_PRIORITY["A"], 1.0)
        self.assertGreater(TIER_PRIORITY["A"], TIER_PRIORITY["B"])
        self.assertGreater(TIER_PRIORITY["B"], TIER_PRIORITY["C"])


if __name__ == "__main__":
    unittest.main()
