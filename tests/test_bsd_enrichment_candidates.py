"""BSD candidate selection guard: actionable gaps before per-cycle match cap."""
import unittest
import os
import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
django.setup()

from django.db.models import Q
from provider_data.management.commands.collect_bsd_global_enrichment import (
    DONE_STATUSES,
    SPECS,
    missing_capability_filter,
)


class BSDEnrichmentCandidateTests(unittest.TestCase):
    def test_missing_capability_filter_is_or_of_every_source_kind(self):
        predicate = missing_capability_filter()
        self.assertIsInstance(predicate, Q)
        self.assertEqual(predicate.connector, Q.OR)
        self.assertFalse(predicate.negated)
        expected = {f"have_{kind}": False for _, kind, _ in SPECS}
        self.assertEqual(dict(predicate.children), expected)
        self.assertEqual(len(predicate.children), 4)

    def test_success_partial_and_empty_are_not_retried_indefinitely(self):
        self.assertEqual(set(DONE_STATUSES), {"success", "partial", "empty"})


if __name__ == "__main__":
    unittest.main()
