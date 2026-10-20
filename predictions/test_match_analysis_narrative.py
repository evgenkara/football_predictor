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

    def _v11_payload(self):
        payload = self.payload()

        payload["standings"]["home"].update(
            {
                "played": 7,
                "win": 4,
                "draw": 0,
                "lose": 3,
                "goals_for": 8,
                "goals_against": 8,
                "home_split": {
                    "played": 4,
                    "win": 3,
                    "draw": 0,
                    "lose": 1,
                    "goals_for": 5,
                    "goals_against": 3,
                },
                # Deliberately unrelated to the venue
                # split. Renderer must not use it.
                "home_sequence": [
                    "L",
                    "L",
                    "L",
                    "L",
                    "L",
                ],
            }
        )

        payload["standings"]["away"].update(
            {
                "played": 7,
                "win": 1,
                "draw": 0,
                "lose": 6,
                "goals_for": 8,
                "goals_against": 18,
                "away_split": {
                    "played": 3,
                    "win": 0,
                    "draw": 0,
                    "lose": 3,
                    "goals_for": 2,
                    "goals_against": 10,
                },
                "away_sequence": [
                    "W",
                    "W",
                    "W",
                    "W",
                    "W",
                ],
            }
        )

        payload["form"] = {
            "home": {
                "sample_size": 5,
                "wins": 4,
                "draws": 0,
                "losses": 1,
                "goals_for": 7,
                "goals_against": 4,
                "sequence": [
                    "W",
                    "W",
                    "W",
                    "L",
                    "W",
                ],
            },
            "away": {
                "sample_size": 5,
                "wins": 1,
                "draws": 0,
                "losses": 4,
                "goals_for": 7,
                "goals_against": 10,
                "sequence": [
                    "L",
                    "L",
                    "W",
                    "L",
                    "L",
                ],
            },
        }

        payload["h2h"] = {
            "sample_size": 5,
            "home_team_wins": 1,
            "draws": 2,
            "away_team_wins": 2,
            "home_team_goals": 3,
            "away_team_goals": 5,
        }

        payload["data_quality"][
            "h2h_sample"
        ] = 5

        return payload

    def test_v11_renderer_version_is_explicit(self):
        self.assertEqual(
            RENDERER_VERSION,
            "match_analysis_narrative_v1.2",
        )

    def test_v11_rich_form_uses_aggregates_without_recomputing(
        self,
    ):
        result = render_match_analysis_narrative(
            self._v11_payload(),
            language="ru",
        )

        form = next(
            section
            for section in result["sections"]
            if section["type"] == "form"
        )

        self.assertIn(
            "Последние доступные матчи",
            form["title"],
        )
        self.assertIn(
            "В-Н-П 4-0-1",
            form["text"],
        )
        self.assertIn(
            "мячи 7:4",
            form["text"],
        )
        self.assertIn(
            "В-Н-П 1-0-4",
            form["text"],
        )
        self.assertIn(
            "мячи 7:10",
            form["text"],
        )

    def test_v11_rich_form_is_localized_in_en_and_uk(
        self,
    ):
        payload = self._v11_payload()

        en = render_match_analysis_narrative(
            payload,
            language="en",
        )
        uk = render_match_analysis_narrative(
            payload,
            language="uk",
        )

        en_form = next(
            section
            for section in en["sections"]
            if section["type"] == "form"
        )
        uk_form = next(
            section
            for section in uk["sections"]
            if section["type"] == "form"
        )

        self.assertIn(
            "Latest Available Matches",
            en_form["title"],
        )
        self.assertIn(
            "W-D-L 4-0-1",
            en_form["text"],
        )
        self.assertIn(
            "goals 7:4",
            en_form["text"],
        )

        self.assertIn(
            "Останні доступні матчі",
            uk_form["title"],
        )
        self.assertIn(
            "В-Н-П 4-0-1",
            uk_form["text"],
        )
        self.assertIn(
            "голи 7:4",
            uk_form["text"],
        )

    def test_v11_standings_use_overall_and_current_venue_splits(
        self,
    ):
        result = render_match_analysis_narrative(
            self._v11_payload(),
            language="en",
        )

        standings = next(
            section
            for section in result["sections"]
            if section["type"] == "standings"
        )

        self.assertIn(
            "Arsenal: rank 2, 18 pts",
            standings["text"],
        )
        self.assertIn(
            "W-D-L 4-0-3",
            standings["text"],
        )
        self.assertIn(
            "goals 8:8",
            standings["text"],
        )

        self.assertIn(
            "Chelsea: rank 5, 13 pts",
            standings["text"],
        )
        self.assertIn(
            "W-D-L 1-0-6",
            standings["text"],
        )
        self.assertIn(
            "goals 8:18",
            standings["text"],
        )

        self.assertIn(
            "At home, Arsenal: "
            "W-D-L 3-0-1, goals 5:3",
            standings["text"],
        )
        self.assertIn(
            "away from home, Chelsea: "
            "W-D-L 0-0-3, goals 2:10",
            standings["text"],
        )

        # The deliberately misleading sequence values
        # must not override audited venue splits.
        self.assertNotIn(
            "W-D-L 0-0-5",
            standings["text"],
        )
        self.assertNotIn(
            "W-D-L 5-0-0",
            standings["text"],
        )

    def test_v11_h2h_uses_current_match_team_orientation(
        self,
    ):
        result = render_match_analysis_narrative(
            self._v11_payload(),
            language="ru",
        )

        h2h = next(
            section
            for section in result["sections"]
            if section["type"] == "h2h"
        )

        self.assertIn(
            "Победы Arsenal — 1",
            h2h["text"],
        )
        self.assertIn(
            "ничьи — 2",
            h2h["text"],
        )
        self.assertIn(
            "победы Chelsea — 2",
            h2h["text"],
        )
        self.assertIn(
            "Мячи — 3:5",
            h2h["text"],
        )

    def test_v11_missing_form_aggregates_fall_back_without_fabrication(
        self,
    ):
        payload = self.payload()

        payload["form"] = {
            "home": {
                "sample_size": 5,
            },
            "away": {
                "sample_size": 5,
            },
        }

        result = render_match_analysis_narrative(
            payload,
            language="en",
        )

        form = next(
            section
            for section in result["sections"]
            if section["type"] == "form"
        )

        self.assertIn(
            "Pre-match recent-match history",
            form["text"],
        )
        self.assertNotIn(
            "W-D-L",
            form["text"],
        )
        self.assertNotIn(
            "goals",
            form["text"],
        )

    def test_v11_missing_h2h_aggregates_fall_back_without_fabrication(
        self,
    ):
        payload = self.payload()

        payload["h2h"] = {
            "sample_size": 4,
        }

        result = render_match_analysis_narrative(
            payload,
            language="en",
        )

        h2h = next(
            section
            for section in result["sections"]
            if section["type"] == "h2h"
        )

        self.assertIn(
            "4 previous head-to-head meetings",
            h2h["text"],
        )
        self.assertNotIn(
            "wins —",
            h2h["text"],
        )
        self.assertNotIn(
            "Goals —",
            h2h["text"],
        )


    def test_v12_key_factors_are_grounded_in_pre_match_aggregates(self):
        payload = self._v11_payload()
        for language in ("ru", "en", "uk"):
            with self.subTest(language=language):
                result = render_match_analysis_narrative(
                    payload, language=language,
                )
                factors = [
                    section for section in result["sections"]
                    if section["type"] == "key_factors"
                ]
                self.assertEqual(len(factors), 1)
                self.assertEqual(set(factors[0]), {"type", "title", "text"})
                lines = factors[0]["text"].splitlines()
                self.assertEqual(len(lines), 3)
                self.assertTrue(all(line.startswith("• ") for line in lines))
                form, venue, model = lines
                self.assertIn("2.40", form)
                self.assertIn("0.60", form)
                self.assertIn("1.25", venue)
                self.assertIn("0.75", venue)
                self.assertIn("48.0", model)
                self.assertNotIn("0-0-5", factors[0]["text"])
                self.assertNotIn("5-0-0", factors[0]["text"])

    def test_v12_missing_or_inconsistent_samples_are_not_extrapolated(self):
        payload = self._v11_payload()
        payload["form"]["home"]["wins"] = 99
        payload["standings"]["home"]["home_split"]["played"] = 0
        prediction = payload["prediction"]
        prediction["probabilities"] = {
            "home": 0.8, "draw": 0.8, "away": -0.6,
        }
        report = render_match_analysis_narrative(payload, language="en")
        self.assertNotIn(
            "key_factors",
            {section["type"] for section in report["sections"]},
        )

    def test_v12_ignores_form_when_data_quality_gate_rejects_it(self):
        payload = self._v11_payload()
        payload["data_quality"]["warnings"].append("insufficient_home_form")
        result = render_match_analysis_narrative(payload, language="ru")
        factors = next(s for s in result["sections"]
                       if s["type"] == "key_factors")
        self.assertEqual(len(factors["text"].splitlines()), 2)
        self.assertNotIn("2.40", factors["text"])

    def test_v12_factors_never_invent_market_probs_or_injuries(self):
        report = render_match_analysis_narrative(
            self._v11_payload(), language="en",
        )
        factors = next(s for s in report["sections"]
                       if s["type"] == "key_factors")
        self.assertNotIn("BTTS", factors["text"])
        self.assertNotIn("injur", factors["text"].lower())
        self.assertNotIn("over 2.5", factors["text"].lower())
