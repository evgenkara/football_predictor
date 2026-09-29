from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

from predictions.services.full_model_audit import (
    build_inventory,
    discover_management_commands,
    discover_source_modules,
)


class FullModelAuditDiscoveryTests(
    SimpleTestCase
):
    def test_model_arena_modules_are_auto_discovered(
        self,
    ):
        root = (
            Path(
                settings.BASE_DIR
            )
            / "predictions/services/model_arena"
        )

        if not root.exists():
            return

        expected = {
            str(
                path.resolve().relative_to(
                    Path(
                        settings.BASE_DIR
                    ).resolve()
                )
            )
            for path in root.rglob(
                "*.py"
            )
            if path.name
            != "__init__.py"
        }

        discovered = {
            row[
                "path"
            ]
            for row in discover_source_modules()
        }

        self.assertTrue(
            expected.issubset(
                discovered
            ),
            (
                "Full Audit failed to enroll "
                f"model_arena modules: "
                f"{sorted(expected - discovered)}"
            ),
        )

    def test_express_family_is_first_class(
        self,
    ):
        payload = build_inventory()

        express = payload[
            "express_family"
        ]

        self.assertGreater(
            len(
                express
            ),
            0,
            (
                "Existing Magicscore express family "
                "was not discovered by Full Audit."
            ),
        )

        self.assertTrue(
            any(
                (
                    row[
                        "strategy_id"
                    ].startswith(
                        "MSX"
                    )
                    or "EXPRESS"
                    in row[
                        "strategy_id"
                    ]
                )
                for row in express
            )
        )

    def test_pass_a_does_not_calculate_performance(
        self,
    ):
        payload = build_inventory()

        guard = payload[
            "scientific_guard"
        ]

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

        self.assertFalse(
            guard[
                "settlement_payload_parsed"
            ]
        )

        self.assertFalse(
            guard[
                "product_policy_changed"
            ]
        )

    def test_future_enrollment_contract_is_explicit(
        self,
    ):
        payload = build_inventory()

        contract = payload[
            "future_enrollment_contract"
        ]

        self.assertEqual(
            contract[
                "model_arena_modules"
            ],
            "AUTO_INCLUDE_ALL",
        )

        self.assertEqual(
            contract[
                "express_family"
            ],
            "FIRST_CLASS_AUTO_DISCOVERY",
        )

        self.assertEqual(
            contract[
                "unregistered_behavior"
            ],
            (
                "KEEP_VISIBLE_AND_FLAG_FOR_CLASSIFICATION"
            ),
        )

    def test_command_discovery_is_live(
        self,
    ):
        commands = (
            discover_management_commands()
        )

        self.assertGreater(
            len(
                commands
            ),
            0,
        )
