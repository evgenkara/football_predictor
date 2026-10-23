"""No-network tests for the actual 600/day T24 odds product collector."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path


REPO = Path(__file__).resolve().parents[2]


class T24ActivationTests(unittest.TestCase):
    def _run(self, *, failure=False):
        original = (REPO / "scripts/magicscore_api_football_t24_odds.sh").read_text()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "scripts").mkdir()
            (root / ".venv/bin").mkdir(parents=True)
            (root / "logs").mkdir()
            (root / "manage.py").write_text("")
            (root / "scripts/api_football_quota_policy.sh").write_text(
                'export ODDS_DAILY_MAX=600\n'
                'export SAFETY_RESERVE=500\n'
                'export API_FOOTBALL_QUOTA_BUDGETS=odds:600\n'
            )
            stub = root / ".venv/bin/python"
            stub.write_text(
                '#!/usr/bin/env bash\n'
                'echo "$API_FOOTBALL_QUOTA_CONSUMER|$*" > "$TEST_OUTPUT"\n'
                'if [[ "$TEST_FAIL" == "1" ]]; then exit 42; fi\n'
            )
            stub.chmod(0o755)
            script = root / "collector.sh"
            script.write_text(original.replace(
                "PROJECT=/data/projects/football_predictor",
                f"PROJECT={root}",
                1,
            ))
            output = root / "args.txt"
            env = {**os.environ, "TEST_OUTPUT": str(output),
                   "TEST_FAIL": "1" if failure else "0"}
            result = subprocess.run(
                ["bash", str(script)], capture_output=True,
                text=True, env=env, timeout=10,
            )
            return result, output.read_text() if output.exists() else ""

    def test_existing_odds_quota_and_t24_window(self):
        result, output = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("odds|", output)
        for flag in (
            "--hours-min 22", "--hours-max 30", "--max-requests 12",
            "--daily-reserve 500", "--skip-research-archive",
        ):
            self.assertIn(flag, output)
        self.assertNotIn("--run-log", output)

    def test_transport_failure_reaches_systemd(self):
        result, output = self._run(failure=True)
        self.assertEqual(result.returncode, 42)
        self.assertIn("--max-requests 12", output)

    def test_service_and_timer_are_bounded(self):
        service = (REPO / "deploy/systemd/magicscore-t24-odds.service").read_text()
        timer = (REPO / "deploy/systemd/magicscore-t24-odds.timer").read_text()
        self.assertIn("ExecStart=/bin/bash /etc/magicscore/api-football-t24-odds.sh", service)
        self.assertIn("MemoryMax=2000M", service)
        self.assertIn("MemorySwapMax=0", service)
        self.assertIn("StartLimitBurst=2", service)
        self.assertIn("Environment=PYTHONUNBUFFERED=1", service)
        self.assertIn("OnCalendar=*-*-* *:04,19,34,49:00", timer)
        policy = (REPO / "scripts/api_football_quota_policy.sh").read_text()
        self.assertIn('"odds":600', policy)
        self.assertIn('"match_center":10000', policy)
        self.assertNotIn("api_football_quota.json", service)


if __name__ == "__main__":
    unittest.main()
