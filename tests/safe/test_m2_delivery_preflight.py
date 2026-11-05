"""Regression for M2 Git safety without touching the real checkout or VPS."""
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
PREFLIGHT = ROOT / "scripts" / "magicscore_m2_delivery_preflight.sh"
DELIVERY = ROOT / "scripts" / "magicscore_m2_fair_provider_push.sh"


class M2DeliveryPreflightTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.repo = Path(self.temp.name)
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "test@invalid.example")
        self.git("config", "user.name", "Test")
        for path in (
            "manage.py", "config/settings.py", "provider_data/models.py",
            "scripts/magicscore_m2_fair_provider_push.sh",
            "scripts/magicscore_m2_delivery_preflight.sh",
            "scripts/control_delivery_ack.sh",
            "data_collector/management/commands/collect_api_football_odds.py",
            "web/views.py",
        ):
            p = self.repo / path
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("original\n")
        self.git("add", ".")
        self.git("commit", "-qm", "baseline")
        self.git("update-ref", "refs/remotes/origin/main", self.sha())

    def git(self, *args):
        return subprocess.run(
            ["git", "-C", str(self.repo), *args],
            capture_output=True, text=True, check=True,
        ).stdout.strip()

    def sha(self):
        return self.git("rev-parse", "HEAD")

    def amend_remote(self, path):
        baseline = self.sha()
        p = self.repo / path
        p.write_text(p.read_text() + "upstream change\n")
        self.git("add", path)
        self.git("commit", "-qm", "remote update")
        remote = self.sha()
        self.git("update-ref", "refs/remotes/origin/main", remote)
        self.git("reset", "--hard", baseline)  # disposable temp repository ONLY

    def run_preflight(self):
        return subprocess.run(
            ["bash", "-c", 'source "$1"; m2_delivery_preflight "$2"',
             "_", str(PREFLIGHT), str(self.repo)],
            capture_output=True, text=True,
        )

    def test_bash_syntax(self):
        subprocess.run(["bash", "-n", str(PREFLIGHT)], check=True)
        subprocess.run(["bash", "-n", str(DELIVERY)], check=True)

    def test_equal_main_passes(self):
        p = self.run_preflight()
        self.assertEqual(p.returncode, 0, p.stderr)

    def test_unrelated_new_main_is_allowed(self):
        self.amend_remote("web/views.py")
        p = self.run_preflight()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("delivery dependencies unchanged", p.stdout)

    def test_updated_provider_code_is_rejected(self):
        self.amend_remote("provider_data/models.py")
        p = self.run_preflight()
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("updated delivery dependencies", p.stderr)

    def test_dirty_odds_collector_is_allowed(self):
        p = self.repo / "data_collector/management/commands/collect_api_football_odds.py"
        p.write_text("local uncommitted memory fix\n")
        result = self.run_preflight()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("unrelated tracked edits", result.stdout)

    def test_dirty_provider_model_is_rejected(self):
        (self.repo / "provider_data/models.py").write_text("local edits\n")
        result = self.run_preflight()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("local delivery dependencies modified", result.stderr)

    def test_divergent_main_is_rejected(self):
        self.amend_remote("web/views.py")
        (self.repo / "manage.py").write_text("local new commit\n")
        self.git("add", "manage.py")
        self.git("commit", "-qm", "local diverged")
        result = self.run_preflight()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("diverged", result.stderr)

    def test_detached_head_is_rejected(self):
        self.git("checkout", "--detach", "HEAD")
        result = self.run_preflight()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not main", result.stderr)

    def test_missing_origin_ref_is_rejected(self):
        self.git("update-ref", "-d", "refs/remotes/origin/main")
        result = self.run_preflight()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("missing origin/main", result.stderr)

    def test_each_export_is_bounded_before_remote_transport(self):
        source = DELIVERY.read_text()
        self.assertIn("M2_EXPORT_TIMEOUT_SECONDS=20", source)
        self.assertIn("timeout --signal=TERM --kill-after=2s", source)
        self.assertIn("EXPORT_FAILED status=", source)
        self.assertLess(
            source.index("timeout --signal=TERM --kill-after=2s"),
            source.index("rsync -az --chmod=F640"),
        )

    def test_cursor_commit_requires_exact_ack(self):
        source = DELIVERY.read_text()
        self.assertIn("source \"$BASE/scripts/control_delivery_ack.sh\"", source)
        self.assertIn("magicscore_verify_remote_ack", source)
        self.assertIn("PRODUCT_SYNC_ACK schema=6 kind=provider_archive_delta_v1 result=success", source)
        self.assertLess(source.index("magicscore_verify_remote_ack \"$IMPORT_LOG\""),
                        source.index('atomic_cursor "$CURSOR_FILE" "$next" || exit 1'))


if __name__ == "__main__":
    unittest.main()
