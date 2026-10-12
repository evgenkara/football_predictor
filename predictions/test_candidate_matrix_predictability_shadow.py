from django.test import SimpleTestCase

from predictions.services.model_arena.candidate_matrix_predictability_shadow import (
    classify_btts,
    classify_ou25,
)


class CandidateMatrixPredictabilityTests(
    SimpleTestCase
):
    def test_ou25_high_boundary(self):
        self.assertEqual(
            classify_ou25(
                0.65,
                0.00,
                1.50,
            ),
            ("HIGH_TRUST", False),
        )

    def test_ou25_medium_boundary(self):
        self.assertEqual(
            classify_ou25(
                0.649999,
                0.15,
                1.50,
            ),
            ("MEDIUM_TRUST", False),
        )

    def test_ou25_base(self):
        self.assertEqual(
            classify_ou25(
                0.649999,
                0.149999,
                1.50,
            ),
            ("BASE", False),
        )

    def test_risk_price_boundaries(self):
        self.assertTrue(
            classify_ou25(
                0.50,
                0.00,
                1.80,
            )[1]
        )
        self.assertTrue(
            classify_ou25(
                0.50,
                0.00,
                2.199999,
            )[1]
        )
        self.assertFalse(
            classify_ou25(
                0.50,
                0.00,
                2.20,
            )[1]
        )

    def test_btts_high_boundary(self):
        self.assertEqual(
            classify_btts(0.60),
            "HIGH_TRUST",
        )
        self.assertEqual(
            classify_btts(0.599999),
            "BASE",
        )
