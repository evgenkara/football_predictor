from types import SimpleNamespace

from django.test import SimpleTestCase

from web.services.match_center import (
    _display_fixture_status,
    _status_text,
)


class MatchStatusPriorityTests(SimpleTestCase):

    def test_stale_raw_cannot_override_canonical_status(self):
        expected = {
            "finished": "FT",
            "interrupted": "INT",
            "suspended": "SUSP",
            "postponed": "PST",
            "cancelled": "CANC",
            "abandoned": "ABD",
            "awarded": "AWD",
            "walkover": "WO",
            "scheduled": "NS",
        }

        for status, expected_short in expected.items():
            with self.subTest(status=status):
                match = SimpleNamespace(status=status)

                short, elapsed = _display_fixture_status(
                    match, "1H", 44
                )

                label = str(_status_text(
                    match, short, "First Half", elapsed
                ))

                self.assertEqual(short, expected_short)
                self.assertIsNone(elapsed)
                self.assertNotIn("LIVE", label.upper())
                self.assertNotIn("44", label)

    def test_actual_live_keeps_minute(self):
        match = SimpleNamespace(status="live")

        short, elapsed = _display_fixture_status(
            match, "1H", 44
        )

        label = str(_status_text(
            match, short, "First Half", elapsed
        ))

        self.assertEqual(short, "1H")
        self.assertEqual(elapsed, 44)
        self.assertEqual(label, "LIVE · 44′")

    def test_raw_finished_remains_supported(self):
        match = SimpleNamespace(status="live")

        short, elapsed = _display_fixture_status(
            match, "FT", 90
        )

        label = str(_status_text(
            match, short, "Match Finished", elapsed
        ))

        self.assertNotIn("LIVE", label.upper())
