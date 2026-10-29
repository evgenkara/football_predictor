from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[2]


class Stage2DReleaseSafetyTests(unittest.TestCase):
    def test_unattended_fixture_horizon_defaults_to_14_complete_kyiv_days(self):
        script = (ROOT / "scripts/api_football_unattended.sh").read_text()
        self.assertIn('API_FOOTBALL_RECENT_DAYS_FORWARD:-14', script)
        self.assertIn('--days-forward "$RECENT_DAYS_FORWARD"', script)
        self.assertIn('--upcoming-local-days "$RECENT_DAYS_FORWARD"', script)
        self.assertIn('--calendar-timezone Europe/Kyiv', script)
        self.assertIn('RECENT_DAYS_FORWARD < 14', script)
        self.assertIn('integer from 14 to 45', script)
        self.assertNotIn("--days-forward 45", script)

    def test_product_sync_requires_opt_in_beyond_safe_14_day_default(self):
        script = (ROOT / "scripts/magicscore_product_sync_push.sh").read_text()
        self.assertIn('MAGICSCORE_PRODUCT_SYNC_FUTURE_DAYS:-14', script)
        self.assertIn('--future-days "$FUTURE_DAYS"', script)
        self.assertIn('--future-calendar-timezone Europe/Kyiv', script)

        full_script = (
            ROOT / "scripts/magicscore_full_product_from_delivery.sh"
        ).read_text()
        self.assertIn('--future-calendar-timezone Europe/Kyiv', full_script)

    def test_product_sync_ack_requires_import_start_and_success_result(self):
        for relative in (
            "scripts/magicscore_product_sync_push.sh",
            "scripts/magicscore_full_product_from_delivery.sh",
        ):
            script = (ROOT / relative).read_text()
            start = "sudo /usr/bin/systemctl start magicscore-product-import.service"
            result = "systemctl show magicscore-product-import.service -p Result --value"
            ack = "PRODUCT_SYNC_ACK importer=magicscore-product-import.service result=success"
            self.assertIn(start, script)
            self.assertIn(result, script)
            self.assertIn(ack, script)
            self.assertLess(script.index(start), script.index(result))
            self.assertLess(script.index(result), script.index(ack))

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
