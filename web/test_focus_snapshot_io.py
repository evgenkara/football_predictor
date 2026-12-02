"""Dependency-free atomic focus snapshot checks."""
import tempfile
import unittest
from pathlib import Path

from web.services.sitemap_focus_snapshot import read_focus_snapshot, write_focus_snapshot


class FocusSnapshotIOTests(unittest.TestCase):
    def test_atomic_replace_and_failure_preserves_previous(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "focus.json"
            expected = {"tournaments": [3], "matches": [4, 5], "players": [7, 9]}
            self.assertIsNone(read_focus_snapshot(path))
            write_focus_snapshot(expected, path)
            self.assertEqual(read_focus_snapshot(path), {
                kind: tuple(ids) for kind, ids in expected.items()
            })
            for invalid in ([], [9, 7], [7, 7], [False], [0]):
                with self.assertRaises(ValueError):
                    write_focus_snapshot({**expected, "players": invalid}, path)
                self.assertEqual(read_focus_snapshot(path)["players"], (7, 9))
            write_focus_snapshot({**expected, "players": [11]}, path)
            self.assertEqual(read_focus_snapshot(path)["players"], (11,))

    def test_malformed_snapshot_not_published(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "focus.json"
            for raw in ("not json", "[]", '{"version":1}', '{"version":2}'):
                path.write_text(raw)
                self.assertIsNone(read_focus_snapshot(path))
