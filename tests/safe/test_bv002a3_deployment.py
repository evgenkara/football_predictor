"""Offline deployment contracts; subprocesses use temporary files and fake commands."""
import configparser
import fcntl
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
UNITS = ROOT / 'deploy/systemd'


def unit(name):
    config = configparser.ConfigParser(interpolation=None)
    config.read(UNITS / name)
    return config


class DeploymentTests(unittest.TestCase):
    def test_exact_timer_and_shared_lock(self):
        timer = unit('football-api-odds-retry.timer')['Timer']
        self.assertEqual(timer['OnCalendar'], '*-*-* 15:20:00')
        self.assertEqual(timer['Persistent'], 'false')
        self.assertFalse(any(k.startswith('on') and k != 'oncalendar' for k in timer))
        for name, script in [('unattended', 'unattended'), ('odds-retry', 'odds_retry')]:
            service = unit(f'football-api-{name}.service')['Service']
            self.assertEqual(service['ExecStart'], '/usr/bin/flock -n -E 75 /tmp/football_api_football.lock '
                             f'/data/projects/football_predictor/scripts/api_football_{script}.sh')
            self.assertEqual(service['SuccessExitStatus'], '75')
            self.assertEqual(service['Type'], 'oneshot')
            self.assertEqual(service['User'], 'karabass')
            self.assertNotIn('Restart', service)

    def test_shell_syntax_and_no_migration(self):
        for name in ['api_football_unattended.sh', 'api_football_odds_retry.sh', 'deploy_bv002a3_odds_retry.sh']:
            path = ROOT / 'scripts' / name
            subprocess.run(['bash', '-n', str(path)], check=True)
            self.assertNotRegex(path.read_text(), r'\b(?:migrate|sync_restore)\b')

    def test_historical_only_budget_change(self):
        text = (ROOT / 'scripts/api_football_unattended.sh').read_text()
        expected = {'sync_api_football_recent': ('400', None),
                    'collect_api_football_predictions': ('1000', '500'),
                    'collect_api_football_injuries': ('1200', '100'),
                    'collect_api_football_odds': ('1200', '100'),
                    'collect_api_football_global': ('7000', '900')}
        for command, (budget, reserve) in expected.items():
            stage = text.split(command, 1)[1].split('||', 1)[0]
            self.assertEqual(re.search(r'--max-requests (\S+)', stage)[1], budget)
            if reserve:
                self.assertEqual(re.search(r'--daily-reserve (\S+)', stage)[1], reserve)

    def test_odds_only_parameters_output_and_failure_status(self):
        original = (ROOT / 'scripts/api_football_odds_retry.sh').read_text()
        self.assertEqual(re.findall(r'\b(?:collect|sync|normalize|send)_[a-z_]+', original),
                         ['collect_api_football_odds'])
        for status in [0, 7]:
            with tempfile.TemporaryDirectory() as tmp:
                project = Path(tmp)
                python = project / '.venv/bin/python'
                python.parent.mkdir(parents=True)
                python.write_text('#!/bin/bash\nprintf "%s\\n" "$@" > "' + tmp + '/args"\n'
                                  'echo "Retry candidates: 2"\necho "Retry promoted: 1" >&2\n'
                                  f'exit {status}\n')
                python.chmod(0o755)
                script = project / 'retry.sh'
                script.write_text(original.replace('/data/projects/football_predictor', tmp))
                result = subprocess.run(['bash', str(script)], capture_output=True)
                self.assertEqual(result.returncode, status)
                self.assertEqual((project / 'args').read_text().splitlines(), [
                    'manage.py', 'collect_api_football_odds', '--hours-min', '6', '--hours-max', '30',
                    '--max-requests', '450', '--request-interval', '0.25', '--daily-reserve', '400'])
                log = (project / 'logs/api_football_odds_retry.log').read_text()
                for value in ['ODDS RETRY START:', 'ODDS RETRY FINISH:', f'STATUS: {status}',
                              'Retry candidates: 2', 'Retry promoted: 1']:
                    self.assertIn(value, log)

    def test_collision_skips_child_and_preserves_real_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock = Path(tmp) / 'lock'
            marker = Path(tmp) / 'executed'
            with lock.open('w') as handle:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                result = subprocess.run(['flock', '-n', '-E', '75', str(lock), 'touch', str(marker)])
                self.assertEqual(result.returncode, 75)
                self.assertFalse(marker.exists())
            result = subprocess.run(['flock', '-n', '-E', '75', str(lock), 'bash', '-c', 'exit 7'])
            self.assertEqual(result.returncode, 7)

    def test_helper_default_dry_run_and_fail_closed(self):
        original = (ROOT / 'scripts/deploy_bv002a3_odds_retry.sh').read_text()
        self.assertNotRegex(original, r'\b(?:cherry-pick|reset|push|fetch|daemon-reload|restart)\b')
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / '.git').mkdir()
            (project / 'scripts').mkdir()
            (project / 'deploy/systemd').mkdir(parents=True)
            for path in UNITS.glob('football-api-*'):
                (project / 'deploy/systemd' / path.name).write_text(path.read_text())
            for name in ['api_football_unattended.sh', 'api_football_odds_retry.sh']:
                target = project / 'scripts' / name
                target.write_text('#!/bin/bash\nexit 99\n')
                target.chmod(0o755)
            helper = project / 'scripts/deploy_bv002a3_odds_retry.sh'
            helper.write_text(original.replace('/data/projects/football_predictor', tmp))
            bins = project / 'bin'
            bins.mkdir()
            stubs = {
                'git': 'shift 2\ncase "$1" in\nrev-parse) echo "$FAKE_PROJECT";;\n'
                       'branch) echo "${FAKE_BRANCH:-main}";;\nstatus) echo "${FAKE_DIRTY:-}";;\n'
                       'cat-file) exit "${FAKE_MISSING:-0}";;\ndiff) exit "${FAKE_DIFF:-0}";;\nesac\n',
                'systemctl': 'echo "${FAKE_STATE:-inactive}"\n',
                'systemd-analyze': 'exit 0\n',
                'sudo': 'echo MUTATION_ATTEMPT >&2; exit 99\n',
            }
            for name, body in stubs.items():
                path = bins / name
                path.write_text('#!/bin/bash\n' + body)
                path.chmod(0o755)
            env = dict(os.environ, PATH=f'{bins}:/usr/bin:/bin', FAKE_PROJECT=tmp)
            result = subprocess.run(['bash', str(helper)], env=env, text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('DRY RUN: no files changed', result.stdout)
            self.assertNotIn('MUTATION_ATTEMPT', result.stderr)
            for key, value in [('FAKE_BRANCH', 'development'), ('FAKE_DIRTY', ' M tracked'),
                               ('FAKE_MISSING', '1'), ('FAKE_DIFF', '1')]:
                result = subprocess.run(['bash', str(helper)], env=dict(env, **{key: value}),
                                        text=True, capture_output=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('BLOCKED:', result.stderr)
                self.assertNotIn('MUTATION_ATTEMPT', result.stderr)
            result = subprocess.run(['bash', str(helper), '--apply'], env=dict(env, FAKE_BRANCH='other'),
                                    text=True, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn('MUTATION_ATTEMPT', result.stderr)
            result = subprocess.run(['bash', str(helper), '--apply'], env=dict(env, FAKE_STATE='active'),
                                    text=True, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('must be inactive', result.stderr)
            self.assertNotIn('MUTATION_ATTEMPT', result.stderr)

    def test_existing_counter_names_are_preserved(self):
        source = (ROOT / 'data_collector/management/commands/_prospective_context.py').read_text()
        for name in ['retry_candidates', 'retry_attempted', 'retry_promoted',
                     'retry_still_empty', 'successful_existing_skipped']:
            self.assertIn('"' + name + '"', source)


if __name__ == '__main__':
    unittest.main()
