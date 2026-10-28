"""Offline cursor durability tests: no database, provider or VPS access."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from django.core.management.base import CommandError
from provider_data.management.commands.sweep_bsd_native_registry import (
    fresh, advance, save_state, read_state, Command, process_page,
)


class BsdSweepTests(unittest.TestCase):
    def test_stages_advance_in_order(self):
        s = fresh()
        advance(s, {"scanned": 1000, "next_after_id": 2500}, 1000, "tournament")
        self.assertEqual(s["stage"], "tournament")
        advance(s, {"scanned": 4, "next_after_id": 2510}, 1000, "tournament")
        self.assertEqual(s["stage"], "team")
        advance(s, {"scanned": 0, "next_after_id": 0}, 2000, "team")
        self.assertEqual(s["stage"], "match")
        advance(s, {"scanned": 0, "next_after_id": 0}, 1000, "match")
        self.assertTrue(s["complete"])

    def test_checkpoint_is_atomic_and_recovers(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "cursor.json"
            state = fresh()
            state["cursors"]["tournament"] = 123
            save_state(path, state)
            self.assertEqual(read_state(path), state)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_failure_does_not_move_cursor(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "bsd"
            with patch("provider_data.management.commands.sweep_bsd_native_registry.process_page",
                       side_effect=RuntimeError("DB connection lost")):
                with self.assertRaisesRegex(RuntimeError, "DB connection lost"):
                    Command().handle(apply=False, state=str(path), pages=1,
                                     tournament_limit=1000, team_limit=1000,
                                     match_limit=1000, new_pass=False)
            self.assertFalse(Path(str(path) + ".preview").exists())

    def test_apply_requires_stable_match_ready_count(self):
        counts = {"scanned": 1, "next_after_id": 10, "ready": 2}
        with patch("provider_data.management.commands.sweep_bsd_native_registry.run_page",
                   side_effect=[counts, CommandError("Ready changed")]) as run:
            with self.assertRaises(CommandError):
                process_page("match", 0, 1000, True)
            self.assertEqual(run.call_count, 2)

    def test_state_corruption_fails_closed(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "corrupt"
            path.write_text(json.dumps({"version": 1, "stage": "team",
                                        "complete": False, "cursors": {}}))
            with self.assertRaises(CommandError):
                read_state(path)


if __name__ == "__main__":
    unittest.main()
