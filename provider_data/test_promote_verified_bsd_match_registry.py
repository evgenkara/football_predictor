from types import SimpleNamespace
from django.test import SimpleTestCase
from provider_data.management.commands.promote_verified_bsd_match_registry import classify_existing


class MatchPromotionGateTests(SimpleTestCase):
    def row(self, **changes):
        base = dict(decision="unresolved", canonical_object_id=None,
                    canonical_content_type_id=None, is_verified=False)
        base.update(changes)
        return SimpleNamespace(**base)

    def test_unlinked_row_ready(self):
        self.assertEqual(classify_existing(self.row(), 12, 5), "ready")

    def test_already_verified_idempotent(self):
        row = self.row(decision="accepted", canonical_object_id=12,
                       canonical_content_type_id=5, is_verified=True)
        self.assertEqual(classify_existing(row, 12, 5), "already")

    def test_conflicting_match_id_blocked(self):
        row = self.row(canonical_object_id=99, canonical_content_type_id=5)
        self.assertEqual(classify_existing(row, 12, 5), "conflict")

    def test_wrong_entity_type_blocked(self):
        row = self.row(canonical_object_id=12, canonical_content_type_id=6)
        self.assertEqual(classify_existing(row, 12, 5), "conflict")

    def test_manual_rejection_blocked(self):
        self.assertEqual(classify_existing(self.row(decision="rejected"), 12, 5), "conflict")
