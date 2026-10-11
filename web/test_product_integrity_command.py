from datetime import datetime, timezone
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase


class ProductIntegrityCommandTests(SimpleTestCase):
    @patch(
        "web.management.commands.audit_product_integrity."
        "collect_product_integrity_metrics",
        return_value={"schema_version": 1},
    )
    def test_as_of_is_passed_as_timezone_aware_fixed_cutoff(self, collect):
        call_command(
            "audit_product_integrity",
            as_of="2026-10-08T19:30:00+00:00",
            stdout=StringIO(),
        )

        self.assertEqual(
            collect.call_args.kwargs["now"],
            datetime(2026, 10, 8, 19, 30, tzinfo=timezone.utc),
        )

    def test_naive_as_of_is_rejected(self):
        with self.assertRaises(CommandError):
            call_command(
                "audit_product_integrity",
                as_of="2026-10-08T19:30:00",
                stdout=StringIO(),
            )
