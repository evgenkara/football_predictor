"""Run: python manage.py test tests.safe.test_m17c_temporal_quarantine --keepdb"""
from unittest import TestCase
from unittest.mock import patch

from predictions.services.model_arena import m17c_btts_decisiveness_shadow as shadow


class TemporalQuarantineTests(TestCase):
    def verify(self, rows, candidates, outcomes, quarantine=False):
        def validate(row, candidate, freeze, digest):
            error = outcomes.get(row["match_id"])
            if error:
                raise RuntimeError(error)

        with patch.object(shadow, "read_jsonl", return_value=rows), patch.object(
            shadow, "validate_settlement", side_effect=validate
        ):
            return shadow.checked_settlements(
                root="/tmp/nonexistent",
                candidates=candidates,
                freeze={"experiment": "test"}, digest="dummy",
                return_quarantine=quarantine,
            )

    def test_temporal_quarantined_only(self):
        rows = [{"match_id": 1}, {"match_id": 2}]
        c = [{"match_id": 1}, {"match_id": 2}]
        valid, invalid = self.verify(rows, c, {2: "settlement before kickoff 2"}, True)
        self.assertEqual([r["match_id"] for r in valid], [1])
        self.assertEqual([r["match_id"] for r in invalid], [2])
        self.assertEqual(self.verify(rows, c, {2: "settlement before kickoff 2"}), [rows[0]])

    def test_other_integrity_failure_still_fatal(self):
        with self.assertRaisesRegex(RuntimeError, "score/hit mismatch"):
            self.verify([{"match_id": 1}], [{"match_id": 1}],
                        {1: "settlement score/hit mismatch 1"})

    def test_duplicate_fatal_even_when_first_temporal(self):
        with self.assertRaisesRegex(RuntimeError, "duplicate M17C settlement"):
            self.verify([{"match_id": 1}, {"match_id": 1}], [{"match_id": 1}],
                        {1: "settlement before kickoff 1"})

    def test_orphan_fatal(self):
        with self.assertRaisesRegex(RuntimeError, "orphan M17C settlement"):
            self.verify([{"match_id": 2}], [{"match_id": 1}], {})
