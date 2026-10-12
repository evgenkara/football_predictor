"""Independent no-DB/no-network tests: python -m unittest -v tests.safe.test_express_v11_telegram"""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from data_collector.services import express_v11_telegram as m

SHA = "f" * 64


def ticket(eid):
    return {
        "freeze_sha256": SHA, "express_id": f"{eid:024x}", "leg_count": 2,
        "strategy": "PAIRWISE_2LEG", "kyiv_date": "2026-10-10",
        "combined_odds": 2.25,
        "legs": [
            {"match_id": eid * 10 + 1, "selected_outcome": "H", "odds": 1.5},
            {"match_id": eid * 10 + 2, "selected_outcome": "A", "odds": 1.5},
        ],
    }


def settlement(eid):
    return {"freeze_sha256": SHA, "express_id": f"{eid:024x}",
            "kyiv_date": "2026-10-10", "settlement_type": "FINISHED",
            "hit": True, "profit": 1.25}


class FakeNotifier:
    enabled = True
    allowed_user_ids = {"101"}

    def __init__(self, ok=True):
        self.ok = ok
        self.sent = []

    def send(self, text):
        self.sent.append(text)
        return self.ok


class ExpressV11TelegramTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.expresses = self.dir / "prospective_expresses.jsonl"
        self.settlements = self.dir / "prospective_settlements.jsonl"
        self.state = self.dir / "state.json"
        self.lock = self.dir / "lock"
        self.enterContext(patch.object(m.research, "EXPRESSES", self.expresses))
        self.enterContext(patch.object(m.research, "SETTLEMENTS", self.settlements))
        self.enterContext(patch.object(m.research, "load_freeze", return_value=({}, SHA)))

    def enterContext(self, cm):
        obj = cm.__enter__()
        self.addCleanup(cm.__exit__, None, None, None)
        return obj

    def write(self, path, records):
        path.write_text("".join(json.dumps(x) + "\n" for x in records), encoding="utf-8")

    def run_events(self, notifier=None, **kwargs):
        return m.deliver_updates(notifier or FakeNotifier(),
                                 state_path=self.state, lock_path=self.lock, **kwargs)

    def test_empty_no_telegram(self):
        n = FakeNotifier()
        self.assertEqual(self.run_events(n)["action"], "quiet")
        self.assertFalse(n.sent)
        self.assertFalse(self.state.exists())

    def test_delivery_then_no_duplicate_and_new_settlement(self):
        n = FakeNotifier()
        self.write(self.expresses, [ticket(1)])
        self.assertEqual(self.run_events(n)["action"], "sent")
        self.assertIn("×2.25", n.sent[0])
        self.assertEqual(self.run_events(n)["action"], "quiet")
        self.write(self.settlements, [settlement(1)])
        self.assertEqual(self.run_events(n)["action"], "sent")
        self.assertIn("ПРОШЁЛ", n.sent[1])
        self.assertEqual(len(n.sent), 2)
        self.assertEqual(self.run_events(n)["action"], "quiet")

    def test_dry_run_not_committed(self):
        self.write(self.expresses, [ticket(1)])
        n = FakeNotifier()
        self.assertEqual(self.run_events(n, dry_run=True)["action"], "dry_run")
        self.assertFalse(n.sent)
        self.assertFalse(self.state.exists())

    def test_baseline_skips_old_events(self):
        self.write(self.expresses, [ticket(1)])
        n = FakeNotifier()
        self.assertEqual(self.run_events(n, baseline=True)["action"], "baseline")
        self.assertEqual(self.run_events(n)["action"], "quiet")
        self.write(self.expresses, [ticket(1), ticket(2)])
        self.assertEqual(self.run_events(n)["action"], "sent")
        self.assertIn("#21", n.sent[0])
        self.assertNotIn("#11", n.sent[0])

    def test_failed_delivery_retries(self):
        self.write(self.expresses, [ticket(1)])
        with self.assertRaisesRegex(RuntimeError, "delivery failed"):
            self.run_events(FakeNotifier(ok=False))
        self.assertFalse(self.state.exists())
        self.assertEqual(self.run_events()["action"], "sent")

    def test_batch_is_bounded_and_catches_up(self):
        self.write(self.expresses, [ticket(i) for i in range(1, 14)])
        n = FakeNotifier()
        self.assertEqual(self.run_events(n)["expresses"], 6)
        self.assertEqual(self.run_events(n)["expresses"], 6)
        self.assertEqual(self.run_events(n)["expresses"], 1)
        self.assertEqual(self.run_events(n)["action"], "quiet")
        self.assertEqual(len(n.sent), 3)

    def test_bad_source_and_cursor_rollback_refused(self):
        self.write(self.expresses, [ticket(1), ticket(1)])
        with self.assertRaisesRegex(RuntimeError, "duplicate"):
            self.run_events()
        self.write(self.expresses, [ticket(1)])
        self.run_events()
        self.write(self.expresses, [])
        with self.assertRaisesRegex(RuntimeError, "shrank"):
            self.run_events()

    def test_corrupted_state_and_freeze_refused(self):
        self.write(self.expresses, [ticket(1)])
        self.run_events()
        value = json.loads(self.state.read_text())
        value["freeze_sha256"] = "wrong"
        self.state.write_text(json.dumps(value))
        with self.assertRaisesRegex(RuntimeError, "state is invalid"):
            self.run_events()

    def test_unconfigured_notifier_never_acks(self):
        self.write(self.expresses, [ticket(1)])
        n = FakeNotifier()
        n.allowed_user_ids = set()
        with self.assertRaisesRegex(RuntimeError, "not configured"):
            self.run_events(n)
        self.assertFalse(self.state.exists())

    def test_format_report_zero_and_real(self):
        row = {"n_resolved": 0, "n_finished": 0, "n_refunded": 0,
               "wins": 0, "hit_rate_ex_refunds": None,
               "roi_per_resolved_1u_stake": None,
               "total_profit_1u_stake": 0}
        payload = {"experiment": "express_router_v1_1", "leg_evaluations": 6,
                   "eligible_legs": 4, "expresses": 2, "resolved": 0,
                   "pending": 2, "distinct_kyiv_dates_with_resolutions": 0,
                   "performance": row,
                   "strategies": {"PAIRWISE_2LEG": row, "PAIRWISE_3LEG": row}}
        result = m.format_report(payload)
        self.assertIn("≥2.00", result)
        self.assertIn("н/д", result)
        self.assertIn("НЕ ДЛЯ ПУБЛИКАЦИИ", result)
        self.assertNotIn("None", result)


if __name__ == "__main__":
    unittest.main()
