from pathlib import Path
from unittest import TestCase


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = PROJECT_ROOT / "scripts"
SYSTEMD = PROJECT_ROOT / "deploy" / "systemd"


class MagicscoreAutomationTests(TestCase):
    def setUp(self):
        self.results_script = (SCRIPTS / "magicscore_results_refresh.sh").read_text()
        self.record_script = (SCRIPTS / "magicscore_record_prospective.sh").read_text()
        self.results_service = (
            SYSTEMD / "magicscore-results-refresh.service"
        ).read_text()
        self.results_timer = (SYSTEMD / "magicscore-results-refresh.timer").read_text()
        self.record_service = (
            SYSTEMD / "magicscore-record-prospective.service"
        ).read_text()
        self.record_timer = (
            SYSTEMD / "magicscore-record-prospective.timer"
        ).read_text()

    def test_scripts_use_expected_project_python_and_distinct_locks(self):
        expected_root = 'PROJECT_ROOT="/data/projects/football_predictor"'
        expected_python = 'PYTHON="$PROJECT_ROOT/.venv/bin/python"'
        self.assertIn(expected_root, self.results_script)
        self.assertIn(expected_root, self.record_script)
        self.assertIn(expected_python, self.results_script)
        self.assertIn(expected_python, self.record_script)
        self.assertIn("set -euo pipefail", self.results_script)
        self.assertIn("set -euo pipefail", self.record_script)
        self.assertIn("export PYTHONUNBUFFERED=1", self.record_script)
        self.assertIn("flock --nonblock 9", self.results_script)
        self.assertIn("flock --nonblock 9", self.record_script)
        self.assertIn("magicscore_results_refresh.lock", self.results_script)
        self.assertNotIn("magicscore_results_refresh.lock", self.record_script)
        self.assertIn("magicscore_record_prospective.lock", self.record_script)
        self.assertNotIn("magicscore_record_prospective.lock", self.results_script)

    def test_results_script_syncs_recent_then_settles(self):
        sync = self.results_script.index("manage.py sync_api_football_recent")
        settle = self.results_script.index("manage.py settle_magicscore_v091")
        self.assertLess(sync, settle)
        self.assertIn("API_FOOTBALL_QUOTA_CONSUMER=recent", self.results_script)
        for option in (
            "--days-back 1",
            "--days-forward 0",
            "--max-requests 100",
            "--request-interval 0.25",
        ):
            self.assertIn(option, self.results_script)
        self.assertNotIn("api_football_unattended", self.results_script)
        self.assertNotIn("report_magicscore_v091", self.results_script)

    def test_recorder_uses_frozen_artifact_without_api_commands(self):
        artifact = (
            "$PROJECT_ROOT/artifacts/production/"
            "magicscore_1x2_v0.9.1_20260915T004255+0300"
        )
        self.assertIn(artifact, self.record_script)
        self.assertIn("manage.py record_magicscore_v091", self.record_script)
        self.assertIn("--hours-ahead 24", self.record_script)
        self.assertNotIn("sync_api_football", self.record_script)
        self.assertNotIn("collect_api_football", self.record_script)
        self.assertNotIn("fit_magicscore", self.record_script)

    def test_units_reference_the_expected_scripts_and_schedules(self):
        root = "/data/projects/football_predictor"
        self.assertIn(f"WorkingDirectory={root}", self.results_service)
        self.assertIn("Type=oneshot", self.results_service)
        self.assertIn(f"EnvironmentFile={root}/.env", self.results_service)
        self.assertIn(
            f"ExecStart={root}/scripts/magicscore_results_refresh.sh",
            self.results_service,
        )
        self.assertIn("OnCalendar=*:0/15", self.results_timer)
        self.assertIn("Persistent=true", self.results_timer)

        self.assertIn(f"WorkingDirectory={root}", self.record_service)
        self.assertIn("Type=oneshot", self.record_service)
        self.assertIn(f"EnvironmentFile={root}/.env", self.record_service)
        self.assertIn(
            f"ExecStart={root}/scripts/magicscore_record_prospective.sh",
            self.record_service,
        )
        self.assertIn("OnCalendar=hourly", self.record_timer)
        self.assertIn("Persistent=true", self.record_timer)
