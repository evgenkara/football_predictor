"""Pure offline budget checks: no provider HTTP or database."""
import unittest
from scripts.magicscore_bsd_enrichment_safe import allowed_requests, enrichment_status_line


class BSDScheduledBudgetTest(unittest.TestCase):
    def test_normal_cycle_keeps_hard_cap(self):
        self.assertEqual(allowed_requests(used=3, latest_remaining=7497), 60)

    def test_daily_budget_exhausted(self):
        self.assertEqual(allowed_requests(used=720, latest_remaining=6000), 0)

    def test_partially_used_daily_budget(self):
        self.assertEqual(allowed_requests(used=690, latest_remaining=6000), 30)

    def test_provider_reserve_wins(self):
        self.assertEqual(allowed_requests(used=0, latest_remaining=275), 25)
        self.assertEqual(allowed_requests(used=0, latest_remaining=250), 0)

    def test_only_safe_conservative_thresholds(self):
        self.assertEqual(allowed_requests(
            used=0, latest_remaining=10000), 60)
        self.assertEqual(allowed_requests(
            used=0, latest_remaining=None), 60)

    def test_unlimited_has_per_cycle_cap_but_no_fake_720_daily_cap(self):
        self.assertEqual(allowed_requests(
            used=100_000, latest_remaining=0, cycle_max=12,
            unlimited=True,
        ), 12)
        self.assertEqual(allowed_requests(
            used=720, latest_remaining=250, unlimited=True,
        ), 60)

    def test_paid_enrichment_status_formats_unlimited(self):
        result = enrichment_status_line(
            day="2026-10-25", used=150000, remaining=None, budget=60,
            daily_cap="unlimited", reserve=0,
        )
        self.assertIn("daily_cap=unlimited", result)
        self.assertIn("cycle_budget=60", result)

    def test_free_enrichment_status_formats_integer_cap(self):
        result = enrichment_status_line(
            day="2026-10-25", used=100, remaining=7450, budget=60,
            daily_cap=720, reserve=250,
        )
        self.assertIn("daily_cap=720", result)

    def test_paid_flag_rejects_nonboolean(self):
        with self.assertRaises(ValueError):
            allowed_requests(
                used=0, latest_remaining=None, unlimited="1",
            )

    def test_fail_closed_on_invalid_inputs(self):
        for kwargs in (
            {"used": -1, "latest_remaining": 1000},
            {"used": 0.5, "latest_remaining": 1000},
            {"used": 0, "latest_remaining": -1},
            {"used": 0, "latest_remaining": True},
            {"used": 0, "latest_remaining": 1000, "daily_max": -1},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                allowed_requests(**kwargs)


if __name__ == "__main__":
    unittest.main()
