from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from django.test import SimpleTestCase

from predictions.services.evidence_registry import (
    default_registry,
)

from predictions.services.predictability_profile_builder import (
    exact_m16g,
    latest_m16l,
    market_to_state,
    model_margin,
    selected_probability,
)


class PredictabilityProfileBuilderTests(
    SimpleTestCase
):
    def snapshot(self):
        return SimpleNamespace(
            pk=10,
            match_id=100,
            predicted_outcome="H",
            p_home=0.70,
            p_draw=0.20,
            p_away=0.10,
            confidence=0.70,
            generated_at=datetime(
                2026,
                9,
                27,
                8,
                0,
                tzinfo=timezone.utc,
            ),
            kickoff=datetime(
                2026,
                9,
                27,
                12,
                0,
                tzinfo=timezone.utc,
            ),
        )

    def test_selected_probability(self):
        self.assertEqual(
            selected_probability(
                self.snapshot()
            ),
            0.70,
        )

    def test_model_margin(self):
        self.assertAlmostEqual(
            model_margin(
                self.snapshot()
            ),
            0.50,
        )

    def test_market_state(self):
        market = {
            "odds": 1.50,
            "odds_snapshot": (
                SimpleNamespace(
                    pk=55,
                    captured_at=datetime(
                        2026,
                        9,
                        27,
                        9,
                        0,
                        tzinfo=timezone.utc,
                    ),
                )
            ),
        }

        state = market_to_state(
            market
        )

        self.assertEqual(
            state.odds,
            1.50,
        )

        self.assertAlmostEqual(
            state.implied_probability,
            2 / 3,
        )

        self.assertEqual(
            state.snapshot_id,
            55,
        )

    def test_m16g_temporal_guard(self):
        with TemporaryDirectory() as tmp:

            root = Path(tmp)

            path = (
                root
                / "model_arena"
                / "m16g_1x2_fragility_shadow_v1"
                / "prospective_candidates.jsonl"
            )

            path.parent.mkdir(
                parents=True
            )

            path.write_text(
                (
                    '{"prediction_snapshot_id":10,'
                    '"predicted_outcome":"H",'
                    '"candidate_created_at":'
                    '"2026-09-27T11:00:00+00:00",'
                    '"primary_fragility_score":-0.4}'
                    "\n"
                ),
                encoding="utf-8",
            )

            row, reason = exact_m16g(
                snapshot=self.snapshot(),
                decision_at=datetime(
                    2026,
                    9,
                    27,
                    10,
                    0,
                    tzinfo=timezone.utc,
                ),
                artifact_root=root,
            )

            self.assertIsNone(
                row
            )

            self.assertEqual(
                reason,
                "M16G_CREATED_AFTER_DECISION",
            )

    def test_latest_m16l_is_contemporaneous(
        self,
    ):
        with TemporaryDirectory() as tmp:

            root = Path(tmp)

            path = (
                root
                / "model_arena"
                / "m16l_temporal_market_movement_shadow_v1"
                / "prospective_candidates.jsonl"
            )

            path.parent.mkdir(
                parents=True
            )

            path.write_text(
                "\n".join(
                    [
                        (
                            '{"match_id":100,'
                            '"predicted_outcome":"H",'
                            '"candidate_created_at":'
                            '"2026-09-27T09:00:00+00:00",'
                            '"adverse_move_t24_t6":0.02}'
                        ),
                        (
                            '{"match_id":100,'
                            '"predicted_outcome":"H",'
                            '"candidate_created_at":'
                            '"2026-09-27T11:00:00+00:00",'
                            '"adverse_move_t24_t6":0.99}'
                        ),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )

            row, reason = latest_m16l(
                snapshot=self.snapshot(),
                decision_at=datetime(
                    2026,
                    9,
                    27,
                    10,
                    0,
                    tzinfo=timezone.utc,
                ),
                artifact_root=root,
            )

            self.assertIsNone(
                reason
            )

            self.assertEqual(
                row[
                    "adverse_move_t24_t6"
                ],
                0.02,
            )

    def test_registry_has_no_product_permissions(
        self,
    ):
        registry = default_registry()

        for item in (
            registry.registrations()
        ):
            self.assertFalse(
                item.permissions.product_enabled()
            )


class PredictabilityBuilderV02FeatureFamilyTests(
    SimpleTestCase
):
    def test_market_support_aligned(
        self,
    ):
        from predictions.services.predictability_profile_builder import (
            market_support_family_from_m16g,
        )

        snapshot = SimpleNamespace(
            pk=1,
            predicted_outcome="H",
        )

        row = {
            "market_home": 0.60,
            "market_draw": 0.25,
            "market_away": 0.15,
            "market_ha_gap": 0.45,
            "primary_fragility_score": -0.45,
        }

        family = (
            market_support_family_from_m16g(
                snapshot=snapshot,
                row=row,
                selected_model_probability=0.70,
            )
        )

        self.assertEqual(
            family.support_rank,
            1,
        )

        self.assertTrue(
            family.aligned
        )

        self.assertAlmostEqual(
            family.support_margin,
            0.35,
        )

        self.assertAlmostEqual(
            family.ha_separation,
            0.45,
        )

        self.assertAlmostEqual(
            family.model_market_gap,
            0.10,
        )

    def test_market_support_opposed(
        self,
    ):
        from predictions.services.predictability_profile_builder import (
            market_support_family_from_m16g,
        )

        snapshot = SimpleNamespace(
            pk=5991,
            predicted_outcome="H",
        )

        row = {
            "market_home": 0.0943,
            "market_draw": 0.1494,
            "market_away": 0.7563,
            "market_ha_gap": 0.6620,
            "primary_fragility_score": -0.6620,
        }

        family = (
            market_support_family_from_m16g(
                snapshot=snapshot,
                row=row,
                selected_model_probability=0.5368,
            )
        )

        self.assertEqual(
            family.support_rank,
            3,
        )

        self.assertFalse(
            family.aligned
        )

        self.assertAlmostEqual(
            family.support_margin,
            -0.6620,
            places=4,
        )

        self.assertAlmostEqual(
            family.model_market_gap,
            0.4425,
            places=4,
        )


class PredictabilityBuilderMarketProvenanceTests(
    SimpleTestCase
):
    def test_m16g_provenance_mapping(
        self,
    ):
        from predictions.services.predictability_profile_builder import (
            market_support_family_from_m16g,
        )

        snapshot = SimpleNamespace(
            pk=5528,
            predicted_outcome="A",
        )

        row = {
            "market_home":
                0.28065739570164344,

            "market_draw":
                0.23388116308470291,

            "market_away":
                0.4854614412136535,

            "market_ha_gap":
                0.20480404551201004,

            "primary_fragility_score":
                -0.20480404551201004,

            "t24_captured_at":
                "2026-09-26T09:40:14.370672+00:00",

            "t24_source_updated_at":
                "2026-09-26T08:15:31+00:00",

            "decision_point_at":
                "2026-09-26T09:40:14.370672+00:00",

            "candidate_created_at":
                "2026-09-26T09:42:33.942569+00:00",
        }

        family = (
            market_support_family_from_m16g(
                snapshot=snapshot,
                row=row,
                selected_model_probability=0.80544,
            )
        )

        self.assertEqual(
            family.reference_frame,
            "M16G_T24",
        )

        self.assertEqual(
            family.observed_at,
            row[
                "t24_captured_at"
            ],
        )

        self.assertEqual(
            family.source_updated_at,
            row[
                "t24_source_updated_at"
            ],
        )

        self.assertEqual(
            family.decision_ready_at,
            row[
                "decision_point_at"
            ],
        )

        self.assertEqual(
            family.candidate_recorded_at,
            row[
                "candidate_created_at"
            ],
        )

        self.assertNotEqual(
            family.observed_at,
            family.candidate_recorded_at,
        )
