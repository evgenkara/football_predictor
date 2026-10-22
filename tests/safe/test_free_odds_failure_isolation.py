"""Offline test of FREE odds one-source-fails-but-others-still-run.

No provider HTTP, no data files outside a temporary tree, and no real quota debit.
"""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path


REPO = Path(__file__).resolve().parents[2]


class FreeOddsIndependentSourcesTests(unittest.TestCase):
    def _run(self, failure):
        original = (REPO / "scripts/magicscore_free_odds_cycle.sh").read_text()
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / ".venv/bin").mkdir(parents=True)
            (base / "logs").mkdir()
            (base / "manage.py").write_text("")
            executor = base / ".venv/bin/python"
            executor.write_text(
                "#!/usr/bin/env bash\n"
                "echo \"$*\" >> \"$MAGICSCORE_TEST_CALLS\"\n"
                "if [[ \"$*\" == *\"$MAGICSCORE_TEST_FAIL\"* ]]; then exit 42; fi\n"
                "exit 0\n"
            )
            executor.chmod(0o755)
            script = base / "odds.sh"
            script.write_text(
                original.replace(
                    "PROJECT=/data/projects/football_predictor",
                    f"PROJECT={base}",
                    1,
                )
            )
            output = base / "calls.txt"
            env = {
                **os.environ,
                "MAGICSCORE_FREE_ODDS_COLLECT_ENABLED": "1",
                "MAGICSCORE_TEST_CALLS": str(output),
                "MAGICSCORE_TEST_FAIL": failure,
            }
            result = subprocess.run(
                ["bash", str(script)], env=env,
                capture_output=True, text=True, timeout=10,
            )
            calls = output.read_text().splitlines()
            return result, calls

    def test_first_source_failure_does_not_skip_other_two(self):
        result, calls = self._run("--source the_odds_api")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(len(calls), 3)
        self.assertIn("FREE ODDS: FAILED source=the_odds_api", result.stderr)
        self.assertIn("FREE ODDS: OK source=propline", result.stdout)
        self.assertIn("FREE ODDS: OK source=propline_extended", result.stdout)

    def test_all_sources_success(self):
        result, calls = self._run("no_match")
        self.assertEqual(result.returncode, 0)
        self.assertEqual(len(calls), 3)
        self.assertIn("FREE ODDS: bounded cycle finished", result.stdout)


if __name__ == "__main__":
    unittest.main()
