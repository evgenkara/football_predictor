"""Offline proof: actual /etc wrapper pins delivery, survives partial odds failure."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path


REPO = Path(__file__).resolve().parents[2]
PIN = "b" * 40


class FreeOddsDeliveryWrapperTests(unittest.TestCase):
    def run_wrapper(self, *, pin=PIN, checkout=PIN, fail=""):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            base = root / "base"
            wt = root / "delivery"
            mockbin = root / "bin"
            (base / ".venv/bin").mkdir(parents=True)
            (base / "logs").mkdir()
            wt.mkdir()
            mockbin.mkdir()
            git = mockbin / "git"
            git.write_text(
                '#!/usr/bin/env bash\n'
                'if [[ "$3" == rev-parse && "$4" == HEAD ]]; then\n'
                '  echo "$TEST_CHECKOUT"\n'
                'elif [[ "$3" == status ]]; then\n'
                '  exit 0\n'
                'else\n'
                '  echo "UNEXPECTED GIT COMMAND" >&2; exit 9\n'
                'fi\n'
            )
            git.chmod(0o755)
            runner = base / ".venv/bin/python"
            runner.write_text(
                '#!/usr/bin/env bash\n'
                'echo "$*" >> "$TEST_LOG"\n'
                'if [[ "$*" == *"$TEST_FAIL"* && -n "$TEST_FAIL" ]]; then exit 42; fi\n'
                'exit 0\n'
            )
            runner.chmod(0o755)
            source = (REPO / "scripts/magicscore_free_odds_from_delivery.sh").read_text()
            marker = "__MAGICSCORE_FREE_ODDS_DELIVERY_COMMIT__"
            self.assertEqual(source.count(marker), 1)
            # Mirror the installer: inject a real immutable SHA into a
            # standalone runtime script, never into the Django .env file.
            source = source.replace(marker, pin).replace(
                "BASE=/data/projects/football_predictor", f"BASE={base}", 1,
            ).replace(
                "WT=/data/projects/football_predictor_delivery", f"WT={wt}", 1,
            )
            script = root / "wrapper.sh"
            script.write_text(source)
            log = root / "calls.txt"
            env = {
                **os.environ,
                "PATH": str(mockbin) + ":" + os.environ["PATH"],
                "MAGICSCORE_FREE_ODDS_COLLECT_ENABLED": "1",
                "MAGICSCORE_PROVIDER_DELIVERY_SHA": "",  # deliberately absent from root .env
                "TEST_CHECKOUT": checkout,
                "TEST_LOG": str(log),
                "TEST_FAIL": fail,
            }
            proc = subprocess.run(
                ["bash", str(script)], env=env,
                capture_output=True, text=True, timeout=10,
            )
            calls = log.read_text().splitlines() if log.exists() else []
            return proc, calls

    def test_main_moves_but_pinned_checkout_still_runs(self):
        result, calls = self.run_wrapper()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(calls), 3)

    def test_first_source_failure_does_not_skip_other_sources(self):
        result, calls = self.run_wrapper(fail="--source the_odds_api")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(len(calls), 3)
        self.assertIn("FAILED source=the_odds_api", result.stderr)
        self.assertIn("OK source=propline_extended", result.stdout)

    def test_missing_pin_fails_closed_without_provider_calls(self):
        result, calls = self.run_wrapper(pin="")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(calls, [])
        self.assertIn("immutable delivery commit not installed", result.stderr)

    def test_installed_commit_is_enforced_without_provider_env(self):
        result, calls = self.run_wrapper(pin=PIN, checkout=PIN)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(calls), 3)

    def test_checkout_mismatch_fails_closed_without_provider_calls(self):
        result, calls = self.run_wrapper(checkout="a" * 40)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
