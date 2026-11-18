"""Offline Git ancestry regressions for existing scheduled delivery wrappers.

Runs only in disposable temporary repositories; no provider HTTP, DB, VPS,
production checkouts, systemd, or timers are touched.
"""
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
HELPER = ROOT / "scripts/magicscore_delivery_mainline_guard.sh"


def run(*args, cwd=None, check=True):
    return subprocess.run(args, cwd=cwd, text=True, capture_output=True, check=check)


class MainlineGuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name)
        run("git", "init", "-q", "-b", "main", cwd=self.repo)
        run("git", "config", "user.email", "test@example.invalid", cwd=self.repo)
        run("git", "config", "user.name", "Delivery Test", cwd=self.repo)
        self.write("manage.py", "base")
        self.write("README.md", "base")
        self.commit("base")
        self.base = self.sha()
        run("git", "update-ref", "refs/remotes/origin/main", self.base, cwd=self.repo)

    def write(self, path, data):
        target = self.repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(data)

    def commit(self, message):
        run("git", "add", "-A", cwd=self.repo)
        run("git", "commit", "-qm", message, cwd=self.repo)

    def sha(self):
        return run("git", "rev-parse", "HEAD", cwd=self.repo).stdout.strip()

    def remote_ahead(self, changed):
        for path, value in changed.items():
            self.write(path, value)
        self.commit("remote ahead")
        run("git", "update-ref", "refs/remotes/origin/main",
            self.sha(), cwd=self.repo)
        # Safe: reset applies exclusively to the temporary fixture.
        run("git", "reset", "--hard", self.base, cwd=self.repo)

    def guard(self):
        return run(
            "bash", "-c",
            'source "$1"; magicscore_require_mainline_for_paths "$2" "FULL PRODUCT" manage.py config provider_data scripts/magicscore_full_product_from_delivery.sh scripts/magicscore_delivery_mainline_guard.sh',
            "bash", str(HELPER), str(self.repo), check=False,
        )

    def test_equal_heads_are_allowed(self):
        self.assertEqual(self.guard().returncode, 0)

    def test_remote_ahead_unrelated_docs_are_allowed(self):
        self.remote_ahead({"README.md": "new docs"})
        result = self.guard()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("protected delivery dependencies unchanged", result.stdout)

    def test_remote_ahead_protected_exporter_is_blocked(self):
        self.remote_ahead({"provider_data/models.py": "schema change"})
        result = self.guard()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("remote main changed delivery dependencies", result.stderr)

    def test_remote_ahead_manage_py_is_blocked(self):
        self.remote_ahead({"manage.py": "changed setup"})
        self.assertNotEqual(self.guard().returncode, 0)

    def test_divergence_is_blocked(self):
        self.remote_ahead({"README.md": "remote docs"})
        self.write("other.txt", "local branch commit")
        self.commit("local divergent")
        self.assertIn("diverged", self.guard().stderr)

    def test_nonmain_branch_is_blocked(self):
        run("git", "branch", "-m", "feature", cwd=self.repo)
        self.assertIn("not local main", self.guard().stderr)

    def test_origin_main_missing_is_blocked(self):
        run("git", "update-ref", "-d", "refs/remotes/origin/main", cwd=self.repo)
        self.assertIn("unavailable", self.guard().stderr)

    def test_wrappers_use_shared_guard_and_preserve_dirty_tree_checks(self):
        for filename in (
            "magicscore_full_product_from_delivery.sh",
            "magicscore_free_odds_from_delivery.sh",
        ):
            source = (ROOT / "scripts" / filename).read_text()
            self.assertIn('source "$BASE/scripts/magicscore_delivery_mainline_guard.sh"', source)
            self.assertIn("magicscore_require_mainline_for_paths", source)
            self.assertIn("status --porcelain --untracked-files=no", source)


if __name__ == "__main__":
    unittest.main()
