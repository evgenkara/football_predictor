"""Server/API odds keys and browser rendering must never silently diverge."""
from pathlib import Path

from django.test import SimpleTestCase


class ProbabilityProfileFrontendContractTests(SimpleTestCase):
    @staticmethod
    def _script():
        return (
            Path(__file__).resolve().parent
            / "static" / "web" / "probability-profile.js"
        ).read_text(encoding="utf-8")

    def test_market_consensus_keys_are_translated_to_ui_outcomes(self):
        script = self._script()
        for ui, api in (("H", "HOME"), ("D", "DRAW"), ("A", "AWAY")):
            self.assertIn(f"{ui}: market.probabilities.{api}", script)
        # No empty market can be replaced with the Magicscore model vector.
        self.assertIn("if (!marketAvailable)", script)
        self.assertIn("panel.dataset.noOddsLabel", script)
        self.assertIn("panel.dataset.notValidatedLabel", script)

    def test_match_page_has_explicit_unverified_market_message(self):
        template = (
            Path(__file__).resolve().parent
            / "templates" / "web" / "match_detail.html"
        ).read_text(encoding="utf-8")
        self.assertIn('data-not-validated-label=', template)
        self.assertIn('data-no-odds-label=', template)

    def test_orange_draw_status_is_responsive_and_not_a_result_change(self):
        css = (
            Path(__file__).resolve().parent
            / "static" / "web" / "match-center.css"
        ).read_text(encoding="utf-8")
        self.assertIn(".mc2-recent-form-result.is-D", css)
        self.assertIn("color: #ffbd61;", css)
