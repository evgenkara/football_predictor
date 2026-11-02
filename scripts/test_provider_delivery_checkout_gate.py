"""Offline regression tests for the Product Sync runtime Git preflight.

Only synthetic temporary Git repositories. No SSH, provider HTTP, database, or
systemd changes. Run with: python -m unittest scripts/test_provider_delivery_checkout_gate.py
"""
from pathlib import Path
from tempfile import TemporaryDirectory
import os
import subprocess
import sys
import unittest


SCRIPT = Path(__file__).with_name("magicscore_provider_archive_push.sh")
START = "# Report precise preflight failures."
END = '\nexec 9>"$LOCK"'


def git(worktree, *args):
    return subprocess.check_output(
        ["git", "-C", str(worktree), *args],
        text=True,
        stderr=subprocess.PIPE,
    ).strip()


class ProviderDeliveryCheckoutGateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.wt = Path(self.tmp.name)
        git(self.wt, "init", "-b", "main")
        git(self.wt, "config", "user.email", "check@example.invalid")
        git(self.wt, "config", "user.name", "Delivery Check")
        self.wt.joinpath("scripts").mkdir()
        self.wt.joinpath("web").mkdir()
        self.wt.joinpath("provider_data").mkdir()
        self.wt.joinpath("data_collector/management/commands").mkdir(parents=True)
        self.wt.joinpath("scripts/magicscore_provider_archive_push.sh").write_text("v1\n")
        self.wt.joinpath("provider_data/product_delivery.py").write_text("v1\n")
        self.wt.joinpath("web/home.py").write_text("v1\n")
        self.wt.joinpath("data_collector/management/commands/collect_api_football_odds.py").write_text("v1\n")
        self.wt.joinpath(".env").write_text("test-only\n")
        self.key = self.wt / "fake-key"
        self.key.write_text("test-only\n")
        git(self.wt, "add", "scripts", "web", "provider_data", "data_collector")
        git(self.wt, "commit", "-qm", "baseline")
        git(self.wt, "update-ref", "refs/remotes/origin/main", "HEAD")
        source = SCRIPT.read_text(encoding="utf-8")
        self.guard = source[source.index(START):source.index(END)]
        self.guard += '\necho PREFLIGHT_OK\n'

    def run_gate(self, *, pinned=None):
        env = os.environ.copy()
        env["WT"] = str(self.wt)
        env["PY"] = sys.executable
        env["KEY"] = str(self.key)
        env["MAGICSCORE_PROVIDER_DELIVERY_SHA"] = pinned or ""
        return subprocess.run(
            ["bash", "-euo", "pipefail", "-c", self.guard],
            cwd=self.wt,
            env=env,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=10,
        )

    def remote_advances(self, path):
        with self.wt.joinpath(path).open("a") as fh:
            fh.write("remote update\n")
        git(self.wt, "add", path)
        git(self.wt, "commit", "-qm", "upstream change")
        git(self.wt, "update-ref", "refs/remotes/origin/main", "HEAD")
        git(self.wt, "reset", "--hard", "HEAD~1")

    def test_exact_clean_main_passes(self):
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("PREFLIGHT_OK", result.stdout)

    def test_remote_only_homepage_change_does_not_stop_delivery(self):
        self.remote_advances("web/home.py")
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("delivery files unchanged", result.stdout)

    def test_remote_delivery_change_blocks_old_runtime(self):
        self.remote_advances("provider_data/product_delivery.py")
        result = self.run_gate()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("updated delivery files", result.stderr)

    def test_dirty_delivery_source_blocks(self):
        self.wt.joinpath("provider_data/product_delivery.py").write_text("dirty\n")
        result = self.run_gate()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("delivery dependencies modified", result.stderr)

    def test_dirty_odds_collector_does_not_block_player_delivery(self):
        self.wt.joinpath(
            "data_collector/management/commands/collect_api_football_odds.py"
        ).write_text("memory fix in progress\n")
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("protected delivery paths are clean", result.stdout)

    def test_dirty_unrelated_homepage_does_not_block_player_delivery(self):
        self.wt.joinpath("web/home.py").write_text("page edit\n")
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_dirty_delivery_script_blocks(self):
        self.wt.joinpath("scripts/magicscore_provider_archive_push.sh").write_text("dirty\n")
        result = self.run_gate()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("delivery dependencies modified", result.stderr)

    def test_diverged_runtime_blocks(self):
        self.remote_advances("web/home.py")
        self.wt.joinpath("web/home.py").write_text("local divergence\n")
        git(self.wt, "add", "web/home.py")
        git(self.wt, "commit", "-qm", "divergence")
        result = self.run_gate()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("diverged", result.stderr)

    def test_pinned_checkout_must_match_sha(self):
        sha = git(self.wt, "rev-parse", "HEAD")
        self.assertEqual(self.run_gate(pinned=sha).returncode, 0)
        self.assertIn("pinned checkout SHA mismatch",
                      self.run_gate(pinned="0" * 40).stderr)

    def test_non_main_branch_blocks_unpinned_delivery(self):
        git(self.wt, "checkout", "-qb", "feature")
        self.assertIn("not main", self.run_gate().stderr)


if __name__ == "__main__":
    unittest.main()
