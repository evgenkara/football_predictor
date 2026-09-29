from django.test import SimpleTestCase

from predictions.services.full_model_audit import (
    build_inventory,
)


class FullModelAuditCanonicalCatalogTests(
    SimpleTestCase
):
    @classmethod
    def setUpClass(
        cls,
    ):
        super().setUpClass()

        cls.payload = (
            build_inventory()
        )

        cls.catalog = {
            row[
                "canonical_id"
            ]:
                row
            for row in cls.payload[
                "canonical_catalog"
            ]
        }

    def test_raw_discovery_is_preserved(
        self,
    ):
        self.assertIn(
            "raw_discovery",
            self.payload,
        )

        self.assertGreater(
            self.payload[
                "summary"
            ][
                "raw_lexical_identifiers"
            ],
            100,
        )

    def test_canonical_catalog_is_smaller_than_raw_token_space(
        self,
    ):
        self.assertLess(
            self.payload[
                "summary"
            ][
                "canonical_entities"
            ],
            self.payload[
                "summary"
            ][
                "raw_lexical_identifiers"
            ],
        )

    def test_metric_suffixes_are_not_canonical_entities(
        self,
    ):
        for identifier in (
            "M10R_ACC",
            "M16G_SUPPORT_RANK",
            "V091_HOME",
            "M14_PROBABILITY",
        ):
            self.assertNotIn(
                identifier,
                self.catalog,
            )

    def test_registered_experiments_are_canonical(
        self,
    ):
        for identifier in (
            "M16D",
            "M16G",
            "M16L",
            "M17C",
            "M17D",
            "PREDICTABILITY_SHADOW_ROUTER_V0",
            "PREDICTABILITY_SHADOW_ROUTER_V01",
            "TELEGRAM_SELECTOR_ARENA_V1",
        ):
            self.assertIn(
                identifier,
                self.catalog,
            )

            self.assertTrue(
                self.catalog[
                    identifier
                ][
                    "registered"
                ]
            )

            self.assertEqual(
                self.catalog[
                    identifier
                ][
                    "enrollment_class"
                ],
                "REGISTERED",
            )

    def test_product_router_sources_are_linked(
        self,
    ):
        links = {
            row[
                "experiment_id"
            ]:
                row
            for row in self.payload[
                "registry_links"
            ]
        }

        for identifier in (
            "PREDICTABILITY_SHADOW_ROUTER_V0",
            "PREDICTABILITY_SHADOW_ROUTER_V01",
            "TELEGRAM_SELECTOR_ARENA_V1",
        ):
            self.assertEqual(
                links[
                    identifier
                ][
                    "source_link_status"
                ],
                "LINKED",
            )

    def test_real_artifact_experiments_are_canonical(
        self,
    ):
        expected = (
            "MARKET_RESIDUAL_M10_V1",
            "TOTALS_M14_V1",
            "BTTS_M13_V1",
            "DOUBLE_CHANCE_M15_V1",
            "CROSS_MARKET_PORTFOLIO_V1",
            "CROSS_MARKET_PORTFOLIO_V2",
        )

        for identifier in expected:
            self.assertIn(
                identifier,
                self.catalog,
            )

            self.assertTrue(
                self.catalog[
                    identifier
                ][
                    "artifact_dirs"
                ]
            )

    def test_canonical_express_family_excludes_audit_internals(
        self,
    ):
        express = {
            row[
                "strategy_id"
            ]
            for row in self.payload[
                "canonical_express_family"
            ]
        }

        for identifier in (
            "MSX060",
            "MSX065",
            "MSX6570",
            "MSX6570D",
            "EXPRESS_1X2_SHADOW_060_V1",
            "EXPRESS_1X2_SHADOW_065_V1",
            "EXPRESS_1X2_SHADOW_065_070_V1",
            "EXPRESS_1X2_SHADOW_065_070_DRAW027_V1",
        ):
            self.assertIn(
                identifier,
                express,
            )

        for false_positive in (
            "EXPRESS_FAMILY",
            "EXPRESS_IDS",
            "EXPRESS_IDS_FROM_TEXT",
            "EXPRESS_STRATEGY_RE",
            "EXPRESS_SUMMARY",
        ):
            self.assertNotIn(
                false_positive,
                express,
            )

    def test_v091_is_visible_without_suffix_noise(
        self,
    ):
        self.assertIn(
            "V091",
            self.catalog,
        )

        self.assertNotIn(
            "V091_HOME",
            self.catalog,
        )

        self.assertNotIn(
            "V091_PICK",
            self.catalog,
        )

    def test_pass_a_remains_outcome_blind(
        self,
    ):
        guard = self.payload[
            "scientific_guard"
        ]

        self.assertFalse(
            guard[
                "settlement_payload_parsed"
            ]
        )

        self.assertFalse(
            guard[
                "outcome_payload_interpreted"
            ]
        )

        self.assertFalse(
            guard[
                "accuracy_calculated"
            ]
        )

        self.assertFalse(
            guard[
                "roi_calculated"
            ]
        )

    def test_future_enrollment_contract_is_canonical(
        self,
    ):
        contract = self.payload[
            "future_enrollment_contract"
        ]

        self.assertFalse(
            contract[
                "lexical_tokens_are_entities"
            ]
        )

        self.assertEqual(
            contract[
                "express_family"
            ],
            "FIRST_CLASS_CANONICAL_DISCOVERY",
        )

        self.assertEqual(
            contract[
                "unregistered_behavior"
            ],
            "KEEP_VISIBLE_AS_NEEDS_CLASSIFICATION",
        )
