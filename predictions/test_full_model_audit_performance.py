from django.test import SimpleTestCase

from predictions.services.full_model_audit_performance import (
    grouped_metrics,
    normalize_record,
    performance_metrics,
    wilson_interval,
)


class FullModelAuditPerformanceTests(
    SimpleTestCase
):
    def test_wilson_interval(
        self,
    ):
        low, high = (
            wilson_interval(
                10,
                10,
            )
        )

        self.assertGreater(
            low,
            0.70,
        )

        self.assertAlmostEqual(
            high,
            1.0,
            places=12,
        )

    def test_complete_roi_requires_all_odds(
        self,
    ):
        rows = [
            {
                "group": "ALL",
                "correct": True,
                "void": False,
                "odds": 2.0,
                "probability": 0.70,
                "day": "2026-09-01",
                "side": "H",
            },
            {
                "group": "ALL",
                "correct": False,
                "void": False,
                "odds": 2.0,
                "probability": 0.60,
                "day": "2026-09-01",
                "side": "A",
            },
        ]

        result = performance_metrics(
            rows
        )

        self.assertEqual(
            result[
                "settled_n"
            ],
            2,
        )

        self.assertEqual(
            result[
                "wins"
            ],
            1,
        )

        self.assertTrue(
            result[
                "roi_complete"
            ]
        )

        self.assertEqual(
            result[
                "roi_flat_1u"
            ],
            0.0,
        )

    def test_partial_odds_does_not_publish_full_roi(
        self,
    ):
        rows = [
            {
                "group": "ALL",
                "correct": True,
                "void": False,
                "odds": 2.0,
                "probability": None,
                "day": None,
                "side": None,
            },
            {
                "group": "ALL",
                "correct": False,
                "void": False,
                "odds": None,
                "probability": None,
                "day": None,
                "side": None,
            },
        ]

        result = performance_metrics(
            rows
        )

        self.assertFalse(
            result[
                "roi_complete"
            ]
        )

        self.assertIsNone(
            result[
                "roi_flat_1u"
            ]
        )

        self.assertEqual(
            result[
                "odds_coverage"
            ],
            0.5,
        )

    def test_normalize_record(
        self,
    ):
        selection = {
            "correct": None,
            "selected_odds": 1.80,
            "confidence": 0.70,
            "kickoff":
                "2026-09-29T12:00:00+00:00",
            "pick": "H",
            "policy": "R1",
        }

        settlement = {
            "correct": True,
            "settlement_status": "SETTLED",
        }

        row = normalize_record(
            selection,
            settlement,
        )

        self.assertTrue(
            row[
                "correct"
            ]
        )

        self.assertEqual(
            row[
                "odds"
            ],
            1.80,
        )

        self.assertEqual(
            row[
                "probability"
            ],
            0.70,
        )

        self.assertEqual(
            row[
                "group"
            ],
            "R1",
        )

    def test_grouped_metrics_keeps_policies_separate(
        self,
    ):
        rows = [
            {
                "group": "R0",
                "correct": True,
                "void": False,
                "odds": None,
                "probability": None,
                "day": None,
                "side": None,
            },
            {
                "group": "R1",
                "correct": False,
                "void": False,
                "odds": None,
                "probability": None,
                "day": None,
                "side": None,
            },
        ]

        result = grouped_metrics(
            rows
        )

        self.assertEqual(
            set(
                result
            ),
            {
                "R0",
                "R1",
            },
        )

        self.assertEqual(
            result[
                "R0"
            ][
                "accuracy"
            ],
            1.0,
        )

        self.assertEqual(
            result[
                "R1"
            ][
                "accuracy"
            ],
            0.0,
        )
