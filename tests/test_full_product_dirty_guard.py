"""Regression guard: unrelated odds edits must not block Full Product Sync.

This tests the exact pathspec list used by the read-only Git preflight.
No Django, provider HTTP, PostgreSQL, SSH or running service is involved.
"""
from __future__ import annotations

import re
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/magicscore_full_product_from_delivery.sh"


class FullProductDirtyGuardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        script = SCRIPT.read_text(encoding="utf-8")
        match = re.search(
            r"^FULL_PRODUCT_CRITICAL_PATHS=\(\n(?P<paths>.*?)^\)",
            script,
            re.MULTILINE | re.DOTALL,
        )
        assert match, "Missing protected pathspec list"
        assert '"${FULL_PRODUCT_CRITICAL_PATHS[@]}"' in script
        assert 'merge-base --is-ancestor origin/main HEAD' in script
        cls.pathspecs = shlex.split(match.group("paths"))

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name)

        def git(*args):
            return subprocess.run(
                ["git", "-C", str(self.repo), *args],
                check=True, capture_output=True, text=True,
            )

        self.git = git
        git("init", "-q", "-b", "main")
        git("config", "user.email", "test@example.invalid")
        git("config", "user.name", "Test")
        for path in (
            "data_collector/management/commands/collect_api_football_odds.py",
            "predictions/services/product_sync.py",
            "config/settings.py",
            "scripts/magicscore_full_product_from_delivery.sh",
            "artifacts/provider_product_delivery/v1.cursor",
        ):
            self.change(path, "initial")
        git("add", ".")
        git("commit", "-qm", "initial")

    def change(self, path, data):
        file = self.repo / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(data, encoding="utf-8")

    def dirty(self):
        return self.git(
            "status", "--porcelain", "--untracked-files=no", "--",
            *self.pathspecs,
        ).stdout

    def test_dirty_odds_collector_is_not_a_product_export_blocker(self):
        self.change(
            "data_collector/management/commands/collect_api_football_odds.py",
            "in-progress memory fix",
        )
        self.assertEqual(self.dirty(), "")

    def test_modified_product_export_dependency_still_blocks(self):
        self.change(
            "data_collector/management/commands/collect_api_football_odds.py",
            "in-progress memory fix",
        )
        self.change("predictions/services/product_sync.py", "unsafe edit")
        self.assertIn("predictions/services/product_sync.py", self.dirty())

    def test_runtime_settings_and_delivery_script_remain_protected(self):
        self.change("config/settings.py", "unsafe settings edit")
        self.change("scripts/magicscore_full_product_from_delivery.sh", "unsafe edit")
        dirty = self.dirty()
        self.assertIn("config/settings.py", dirty)
        self.assertIn("scripts/magicscore_full_product_from_delivery.sh", dirty)

    def test_runtime_artifact_cursor_does_not_block(self):
        self.change("artifacts/provider_product_delivery/v1.cursor", "42")
        self.assertEqual(self.dirty(), "")


if __name__ == "__main__":
    unittest.main()
