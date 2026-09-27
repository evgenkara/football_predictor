import json
from pathlib import Path
from tempfile import TemporaryDirectory

from django.test import SimpleTestCase

from predictions.services.evidence_registry import (
    EvidencePermissions,
    ScientificStatus,
    default_registry,
)


class EvidenceRegistryTests(
    SimpleTestCase
):
    def test_registry_contains_expected_experiments(
        self,
    ):
        registry = default_registry()

        ids = {
            item.experiment_id
            for item in registry.registrations()
        }

        self.assertEqual(
            ids,
            {
                "M16G",
                "M16L",
                "M16D",
                "M17C",
                "M17D",
                "TELEGRAM_SELECTOR_ARENA_V1",
                "PREDICTABILITY_SHADOW_ROUTER_V0",
                "PREDICTABILITY_SHADOW_ROUTER_V01",
            },
        )

    def test_no_current_registration_has_product_permission(
        self,
    ):
        registry = default_registry()

        for item in registry.registrations():

            self.assertFalse(
                item.permissions.product_enabled(),
                item.experiment_id,
            )

    def test_m16g_is_screening_not_product(
        self,
    ):
        registry = default_registry()

        item = registry.get(
            "M16G"
        )

        self.assertEqual(
            item.scientific_status,
            ScientificStatus.FROZEN_PROSPECTIVE,
        )

        self.assertTrue(
            item.permissions.selector_screening
        )

        self.assertFalse(
            item.permissions.publication_veto
        )

        self.assertFalse(
            item.permissions.product_router
        )

    def test_runtime_reads_counts_but_does_not_promote_status(
        self,
    ):
        with TemporaryDirectory() as tmp:

            root = Path(tmp)

            directory = (
                root
                / "model_arena"
                / "m16g_1x2_fragility_shadow_v1"
            )

            directory.mkdir(
                parents=True
            )

            (
                directory
                / "prospective_freeze.json"
            ).write_text(
                json.dumps(
                    {
                        "frozen_at":
                            "2026-09-01T00:00:00+00:00",

                        "source_commit":
                            "abc",

                        "sha256":
                            "freeze-hash",

                        "checkpoints":
                            [
                                100,
                                250,
                                500,
                            ],
                    }
                ),
                encoding="utf-8",
            )

            (
                directory
                / "prospective_candidates.jsonl"
            ).write_text(
                "\n".join(
                    [
                        '{"id": 1}',
                        '{"id": 2}',
                    ]
                )
                + "\n",
                encoding="utf-8",
            )

            (
                directory
                / "prospective_settlements.jsonl"
            ).write_text(
                '{"id": 1}\n',
                encoding="utf-8",
            )

            registry = default_registry(
                artifact_root=root
            )

            state = registry.runtime(
                "M16G"
            )

            self.assertEqual(
                state.candidate_n,
                2,
            )

            self.assertEqual(
                state.settlement_n,
                1,
            )

            self.assertEqual(
                state.next_checkpoint,
                100,
            )

            self.assertEqual(
                state.scientific_status,
                ScientificStatus.FROZEN_PROSPECTIVE,
            )

    def test_permissions_are_independent_contract(
        self,
    ):
        permissions = EvidencePermissions(
            research_analysis=True,
            prospective_shadow=True,
        )

        self.assertFalse(
            permissions.product_enabled()
        )


class EvidenceContractIdentityTests(
    SimpleTestCase
):
    def test_m17d_dependency_hash_cannot_become_contract_identity(
        self,
    ):
        from predictions.services.evidence_registry import (
            _extract_hash,
        )

        payload = {
            "m16d_freeze_sha256": "dependency-m16d",
            "m17d_freeze_sha256": "own-m17d",
        }

        value, origin = _extract_hash(
            payload,
            None,
            Path("/nonexistent/freeze.json"),
            (
                "sha256",
                "m17d_freeze_sha256",
                "freeze_sha256",
            ),
        )

        self.assertEqual(
            value,
            "own-m17d",
        )

        self.assertEqual(
            origin,
            "freeze:m17d_freeze_sha256",
        )


class PredictabilityShadowRouterRegistryTests(
    SimpleTestCase
):
    def test_router_is_screening_only(
        self,
    ):
        registry = default_registry()

        item = registry.get(
            "PREDICTABILITY_SHADOW_ROUTER_V0"
        )

        self.assertEqual(
            item.scientific_status,
            ScientificStatus.REJECTED,
        )

        self.assertFalse(
            item.permissions.prospective_shadow
        )

        self.assertFalse(
            item.permissions.selector_screening
        )

        self.assertFalse(
            item.permissions.product_enabled()
        )


class PredictabilityShadowRouterV01RegistryTests(
    SimpleTestCase
):
    def test_v01_is_screening_only(
        self,
    ):
        registry = default_registry()

        old = registry.get(
            "PREDICTABILITY_SHADOW_ROUTER_V0"
        )

        current = registry.get(
            "PREDICTABILITY_SHADOW_ROUTER_V01"
        )

        self.assertEqual(
            old.scientific_status,
            ScientificStatus.REJECTED,
        )

        self.assertEqual(
            current.scientific_status,
            ScientificStatus.PROSPECTIVE_SCREENING,
        )

        self.assertTrue(
            current.permissions.prospective_shadow
        )

        self.assertFalse(
            current.permissions.product_enabled()
        )
