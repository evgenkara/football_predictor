"""Regression tests for API-Football lineup role labels and layout."""
from pathlib import Path

from django.test import SimpleTestCase
from django.utils.translation import override

from web.templatetags.entity_names import player_position_i18n


class MatchLineupRoleDisplayTests(SimpleTestCase):
    def test_api_football_position_codes_are_localized(self):
        expected = {
            "ru": ("Вратарь", "Защитник", "Полузащитник", "Нападающий"),
            "uk": ("Воротар", "Захисник", "Півзахисник", "Нападник"),
            "en": ("Goalkeeper", "Defender", "Midfielder", "Forward"),
        }
        for language, labels in expected.items():
            with self.subTest(language=language), override(language):
                self.assertEqual(
                    tuple(player_position_i18n(pos) for pos in ("G", "D", "M", "F")),
                    labels,
                )
                self.assertEqual(player_position_i18n("Unmapped role"), "Unmapped role")

    def test_compact_lineup_does_not_clip_or_hide_roles(self):
        css = (
            Path(__file__).resolve().parent
            / "static"
            / "web"
            / "match-center.css"
        ).read_text(encoding="utf-8")
        compact = css.split("/* Compact two-column lineups */", 1)[1]
        desktop, mobile = compact.split("/* Mobile */", 1)
        self.assertIn(
            "grid-template-columns: 24px 20px minmax(0, 1fr) minmax(76px, 94px);",
            desktop,
        )
        self.assertIn("text-overflow: ellipsis;", desktop)
        self.assertIn("white-space: nowrap;", desktop)
        # Mobile shows the role underneath the name instead of hiding it.
        self.assertIn(".mc2-player small {\n        display: block;", mobile)
        self.assertIn("grid-column: 3;\n        grid-row: 2;", mobile)
        self.assertNotIn(".mc2-player small {\n        display: none;", mobile)
