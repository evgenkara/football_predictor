from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[2]


class Stage2DReleaseSafetyTests(unittest.TestCase):
    def test_unattended_fixture_horizon_requires_explicit_opt_in(self):
        script = (ROOT / "scripts/api_football_unattended.sh").read_text()
        self.assertIn('API_FOOTBALL_RECENT_DAYS_FORWARD:-8', script)
        self.assertIn('--days-forward "$RECENT_DAYS_FORWARD"', script)
        self.assertNotIn("--days-forward 45", script)

    def test_product_sync_requires_opt_in_beyond_safe_14_day_default(self):
        script = (ROOT / "scripts/magicscore_product_sync_push.sh").read_text()
        self.assertIn('MAGICSCORE_PRODUCT_SYNC_FUTURE_DAYS:-14', script)
        self.assertIn('--future-days "$FUTURE_DAYS"', script)

    def test_stage2e_product_sync_opt_in_is_explicit(self):
        override = (
            ROOT
            / "deploy/systemd"
            / "magicscore-product-sync.service.d"
            / "45-day.conf"
        ).read_text(encoding="utf-8")
        self.assertIn(
            "Environment=MAGICSCORE_PRODUCT_SYNC_FUTURE_DAYS=45",
            override,
        )


if __name__ == "__main__":
    unittest.main()
