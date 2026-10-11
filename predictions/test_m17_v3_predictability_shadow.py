from django.test import SimpleTestCase

from predictions.services.model_arena.m17_v3_predictability_shadow import (
    route_tier,
)


class M17V3PredictabilityRouterTests(SimpleTestCase):

    def test_low_confidence_is_low(self):
        self.assertEqual(
            route_tier(0.449999, 0.30, True),
            "LOW_TRUST",
        )

    def test_45_percent_boundary_is_not_low(self):
        self.assertEqual(
            route_tier(0.45, 0.19, True),
            "MEDIUM_TRUST",
        )

    def test_disagreement_has_low_precedence(self):
        self.assertEqual(
            route_tier(0.80, 0.40, False),
            "LOW_TRUST",
        )

    def test_high_confidence_is_high(self):
        self.assertEqual(
            route_tier(0.60, 0.10, True),
            "HIGH_TRUST",
        )

    def test_high_margin_is_high(self):
        self.assertEqual(
            route_tier(0.55, 0.20, True),
            "HIGH_TRUST",
        )

    def test_remaining_is_medium(self):
        self.assertEqual(
            route_tier(0.55, 0.10, True),
            "MEDIUM_TRUST",
        )
