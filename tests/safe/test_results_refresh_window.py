"""Offline test for bounded 48-hour result refresh, no provider HTTP or DB."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/magicscore_results_refresh.sh"


class ResultRefreshWindowTests(unittest.TestCase):
    def run_cycle(self, hour_minute):
        with tempfile.TemporaryDirectory() as dirname:
            root = Path(dirname)
            project = root / "project"
            mock = root / "mockbin"
            mock.mkdir()
            (project / ".venv/bin").mkdir(parents=True)
            original = SCRIPT.read_text(encoding="utf-8")
            runner = original.replace(
                'readonly PROJECT_ROOT="/data/projects/football_predictor"',
                f'readonly PROJECT_ROOT="{project}"', 1,
            ).replace(
                'readonly LOCK_FILE="/tmp/football_predictor_magicscore_results_refresh.lock"',
                f'readonly LOCK_FILE="{root / "test.lock"}"', 1,
            )
            self.assertNotEqual(runner, original)
            script = root / "runner.sh"
            script.write_text(runner, encoding="utf-8")

            fake_date = mock / "date"
            fake_date.write_text(
                '#!/bin/bash\n'
                'if [[ "$*" == "-u +%H:%M" ]]; then\n'
                '    printf "%s\\n" "$MOCK_UTC_SLOT"\n'
                'else\n'
                '    exec /usr/bin/date "$@"\n'
                'fi\n', encoding="utf-8",
            )
            fake_date.chmod(0o755)
            fake_python = project / ".venv/bin/python"
            fake_python.write_text(
                '#!/bin/bash\n'
                'printf "%s|quota=%s\\n" "$*" '
                '"$API_FOOTBALL_QUOTA_CONSUMER" >> "$MOCK_CALLS"\n'
                'exit 0\n', encoding="utf-8",
            )
            fake_python.chmod(0o755)
            calls = root / "calls"
            proc = subprocess.run(
                ["bash", str(script)],
                env={
                    **os.environ,
                    "PATH": str(mock) + ":" + os.environ["PATH"],
                    "MOCK_UTC_SLOT": hour_minute,
                    "MOCK_CALLS": str(calls),
                },
                capture_output=True, text=True, timeout=8,
            )
            return proc, calls.read_text().splitlines() if calls.exists() else []

    def test_catchup_visits_second_previous_utc_day_only_3hourly(self):
        cases = [
            ("00:00", 2), ("00:01", 2), ("03:02", 2),
            ("09:03", 2), ("21:00", 2),
            ("03:04", 1), ("00:15", 1), ("01:00", 1),
            ("06:30", 1), ("21:45", 1),
        ]
        for slot, expected_days in cases:
            with self.subTest(slot=slot):
                proc, calls = self.run_cycle(slot)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(len(calls), 4)
                self.assertIn(
                    f"manage.py sync_api_football_recent --days-back {expected_days}"
                    " --days-forward 0 --max-requests 100",
                    calls[0],
                )
                self.assertIn("|quota=recent", calls[0])
                self.assertIn(
                    f"days_back={expected_days}", proc.stdout,
                )
                self.assertIn(
                    "MAGICSCORE_RESULTS_REFRESH end=", proc.stdout,
                )

    def test_no_extra_provider_commands_or_quota_changes(self):
        proc, calls = self.run_cycle("12:00")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(
            [call.split()[1].split("|", 1)[0] for call in calls],
            [
                "sync_api_football_recent",
                "settle_magicscore_v091",
                "settle_magicscore_m17_v3_shadow",
                "report_magicscore_m17_v3_shadow",
            ],
        )
        self.assertTrue(all("|quota=recent" in call for call in calls))


if __name__ == "__main__":
    unittest.main()
