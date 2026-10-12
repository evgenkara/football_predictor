import unittest
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import json
from p36_9_quota_status_reconcile import calculate_repair, validate_ledger, ledger_lock, persist_under_lock

LIMITS = {"match_center":650, "odds":600, "odds_retry":1800, "odds_m20":1200}
DAY='2026-10-11'

class ReconcileTests(unittest.TestCase):
    def d(self, remaining=1003, used=None):
        return {"day": DAY, "remaining": remaining, "used": used or {"match_center":1}}

    def test_recovery_keeps_buffer(self):
        r = calculate_repair(self.d(), self.d(), 7376, LIMITS)
        self.assertEqual(r['candidate_remaining'],7276)
        self.assertEqual(r['protected_balance'],4100)
        self.assertEqual(r['safe_headroom_after'],3176)

    def test_parallel_debits_subtracted(self):
        r = calculate_repair(self.d(), self.d(1001,{"match_center":3}), 7376, LIMITS)
        self.assertEqual(r['new_local_charges_during_check'],2)
        self.assertEqual(r['candidate_remaining'],7274)

    def test_backwards_counter_refused(self):
        with self.assertRaises(RuntimeError):
            calculate_repair(self.d(1003,{"odds":7}), self.d(1001,{"odds":6}), 7376, LIMITS)

    def test_no_increase_if_provider_lower(self):
        r=calculate_repair(self.d(3000),self.d(3000), 1000, LIMITS)
        self.assertEqual(r['increase'],0)

    def test_day_mismatch_denied(self):
        with self.assertRaises(RuntimeError):
            validate_ledger(self.d(), '2026-10-12', LIMITS)

    def test_bad_counter_denied(self):
        with self.assertRaises(RuntimeError):
            validate_ledger(self.d(1003, {'match_center': True}), DAY, LIMITS)

    def test_write_backup_and_preserve_used(self):
        with TemporaryDirectory() as d:
            p = Path(d)/'quota.json'
            p.write_text(json.dumps(self.d()))
            (Path(str(p)+'.lock')).touch()
            latest=self.d(); modified=self.d(7276)
            r=calculate_repair(latest,latest,7376,LIMITS)
            with ledger_lock(p):
                backup=persist_under_lock(p,latest,modified,datetime(2026,10,11,6,28,tzinfo=timezone.utc),124,r)
            self.assertEqual(json.loads(backup.read_text()), latest)
            saved=json.loads(p.read_text())
            self.assertEqual(saved['used'], {'match_center':1})
            self.assertEqual(saved['remaining'],7276)
            self.assertEqual(saved['last_p36_9_reconciliation']['provider_used'],124)

if __name__ == '__main__': unittest.main()
