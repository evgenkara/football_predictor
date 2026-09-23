import json

from django.test import SimpleTestCase

from predictions.services.match_analysis_narrative import (
    RENDERER_VERSION,
    render_match_analysis_narrative,
)


class MatchAnalysisNarrativeTests(SimpleTestCase):
    def payload(self):
        return {
            "schema_version": 1,
            "analysis_as_of": (
                "2026-09-23T10:00:00+00:00"
            ),
            "match": {
                "id": 123,
                "kickoff": (
                    "2026-09-23T18:00:00+00:00"
                ),
                "home": {
                    "id": 1,
                    "name": "Arsenal",
                },
                "away": {
                    "id": 2,
                    "name": "Chelsea",
                },
                "status": None,
            },
            "prediction": {
                "model_version": (
                    "magicscore_1x2_v0.9.1"
                ),
                "outcome": "H",
                "prediction_label": "Home win",
                "probabilities": {
                    "home": 0.68,
                    "draw": 0.20,
                    "away": 0.12,
                },
            },
            "official_pick": None,
            "standings": {
                "home": {
                    "rank": 2,
                    "points": 18,
                },
                "away": {
                    "rank": 5,
                    "points": 13,
                },
            },
            "data_quality": {
                "form_sample": {
                    "home": 5,
                    "away": 5,
                },
                "h2h_sample": 4,
                "warnings": [
                    "official_pick_missing",
                ],
            },
        }

    def test_renderer_is_deterministic_and_json_safe(self):
        payload = self.payload()

        first = render_match_analysis_narrative(
            payload,
            language="en",
        )
        second = render_match_analysis_narrative(
            payload,
            language="en",
        )

        self.assertEqual(first, second)

        self.assertEqual(
            first["renderer_version"],
            RENDERER_VERSION,
        )
        self.assertTrue(
            first["deterministic"]
        )

        json.dumps(first)

    def test_ru_en_uk_localization(self):
        payload = self.payload()

        ru = render_match_analysis_narrative(
            payload,
            language="ru",
        )
        en = render_match_analysis_narrative(
            payload,
            language="en",
        )
        uk = render_match_analysis_narrative(
            payload,
            language="uk",
        )

        self.assertEqual(
            ru["language"],
            "ru",
        )
        self.assertEqual(
            en["language"],
            "en",
        )
        self.assertEqual(
            uk["language"],
            "uk",
        )

        self.assertIn(
            "прогноз и анализ",
            ru["title"],
        )
        self.assertIn(
            "Prediction & Analysis",
            en["title"],
        )
        self.assertIn(
            "прогноз та аналіз",
            uk["title"],
        )

        self.assertIn(
            "68%",
            ru["summary"],
        )
        self.assertIn(
            "68%",
            en["summary"],
        )
        self.assertIn(
            "68%",
            uk["summary"],
        )

    def test_model_section_contains_only_payload_probabilities(self):
        result = render_match_analysis_narrative(
            self.payload(),
            language="en",
        )

        model = next(
            section
            for section in result["sections"]
            if section["type"] == "model_view"
        )

        self.assertIn(
            "68%",
            model["text"],
        )
        self.assertIn(
            "20%",
            model["text"],
        )
        self.assertIn(
            "12%",
            model["text"],
        )

    def test_insufficient_form_does_not_create_form_section(self):
        payload = self.payload()

        payload["data_quality"]["form_sample"] = {
            "home": 0,
            "away": 2,
        }
        payload["data_quality"]["warnings"] = [
            "official_pick_missing",
            "insufficient_home_form",
            "insufficient_away_form",
            "no_h2h",
        ]
        payload["data_quality"]["h2h_sample"] = 0

        result = render_match_analysis_narrative(
            payload,
            language="ru",
        )

        section_types = {
            section["type"]
            for section in result["sections"]
        }

        self.assertNotIn(
            "form",
            section_types,
        )
        self.assertNotIn(
            "h2h",
            section_types,
        )

        self.assertIn(
            "недостаточно данных",
            result["data_quality_note"],
        )

    def test_zero_h2h_never_creates_h2h_section(self):
        payload = self.payload()

        payload["data_quality"]["h2h_sample"] = 0
        payload["data_quality"]["warnings"].append(
            "no_h2h"
        )

        result = render_match_analysis_narrative(
            payload,
            language="en",
        )

        self.assertNotIn(
            "h2h",
            {
                section["type"]
                for section in result["sections"]
            },
        )

    def test_official_pick_is_absent_when_payload_has_none(self):
        result = render_match_analysis_narrative(
            self.payload(),
            language="en",
        )

        self.assertNotIn(
            "official_pick",
            {
                section["type"]
                for section in result["sections"]
            },
        )

    def test_official_pick_uses_only_frozen_payload_fields(self):
        payload = self.payload()

        payload["official_pick"] = {
            "selection": "H",
            "selection_label": "Home win",
            "frozen_odds": 1.72,
        }

        payload["data_quality"]["warnings"] = []

        result = render_match_analysis_narrative(
            payload,
            language="en",
        )

        pick = next(
            section
            for section in result["sections"]
            if section["type"] == "official_pick"
        )

        self.assertIn(
            "Home win",
            pick["text"],
        )
        self.assertIn(
            "1.72",
            pick["text"],
        )

    def test_missing_prediction_is_fail_closed(self):
        payload = self.payload()
        payload["prediction"] = None

        result = render_match_analysis_narrative(
            payload,
            language="en",
        )

        self.assertIn(
            "No Magicscore production prediction",
            result["summary"],
        )

        self.assertNotIn(
            "model_view",
            {
                section["type"]
                for section in result["sections"]
            },
        )

        self.assertIn(
            "does not produce a directional conclusion",
            result["conclusion"],
        )

    def test_ua_alias_maps_to_uk(self):
        result = render_match_analysis_narrative(
            self.payload(),
            language="ua",
        )

        self.assertEqual(
            result["language"],
            "uk",
        )


class MatchAnalysisNarrativeProductCopyTests(
    MatchAnalysisNarrativeTests
):
    def test_official_pick_missing_is_not_data_quality_failure(
        self,
    ):
        result = render_match_analysis_narrative(
            self.payload(),
            language="en",
        )

        self.assertEqual(
            result["data_quality_note"],
            "The main pre-match data blocks are available.",
        )

    def test_user_facing_copy_contains_no_cutoff_safe_jargon(
        self,
    ):
        payload = self.payload()

        for language in ("ru", "en", "uk"):
            with self.subTest(language=language):
                result = (
                    render_match_analysis_narrative(
                        payload,
                        language=language,
                    )
                )

                rendered = json.dumps(
                    result,
                    ensure_ascii=False,
                ).lower()

                self.assertNotIn(
                    "cutoff-safe",
                    rendered,
                )
