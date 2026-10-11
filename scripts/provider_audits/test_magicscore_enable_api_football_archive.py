"""Offline regression for permanent API-Football Match Center archiving."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import magicscore_enable_api_football_archive as m

SOURCE = '''#!/usr/bin/env bash
set -euo pipefail
PROJECT=/data/projects/football_predictor
cd "$PROJECT"
source "$PROJECT/scripts/api_football_quota_policy.sh"
export API_FOOTBALL_QUOTA_CONSUMER=match_center
test -n "${API_FOOTBALL_QUOTA_LEDGER:-}"
exec "$PROJECT/.venv/bin/python" manage.py sync_magicscore_match_center \\
 --live-all --commit --max-requests 2 \\
    --upcoming-interval-seconds 900
'''

class Tests(unittest.TestCase):
    def test_patch_preserves_collector_and_quota(self):
        status, patched = m.propose(SOURCE)
        self.assertEqual(status, 'READY')
        self.assertEqual(patched.count('--max-requests 2'), 1)
        self.assertEqual(patched.count('api_football_quota_policy.sh'), 1)
        self.assertTrue(patched.index(m.NEEDLE) < patched.index(m.FLAGS))
        self.assertLess(patched.index(m.COLLECTOR_START), patched.index(m.LINK_MARKER))
        m.validate_script(patched)

    def test_idempotent(self):
        _, patched = m.propose(SOURCE)
        status, again = m.propose(patched)
        self.assertEqual(status, 'ALREADY_INSTALLED')
        self.assertEqual(again, patched)

    def test_unknown_wrapper_refused(self):
        with self.assertRaisesRegex(RuntimeError, 'Unrecognized'):
            m.propose(SOURCE.replace('--max-requests 2', '--max-requests 500'))

    def test_multiple_quota_assignment_refused(self):
        with self.assertRaisesRegex(RuntimeError, 'exactly one'):
            m.propose(SOURCE + m.NEEDLE)

    def test_preexisting_other_flags_refused(self):
        with self.assertRaisesRegex(RuntimeError, 'Other archive'):
            m.propose(SOURCE + 'export MAGICSCORE_P36_HTTP_OBSERVER=1\n')

    def test_real_backup_and_atomic_install(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'sync.sh'
            p.write_text(SOURCE)
            p.chmod(0o750)
            status, backup = m.install(p, SOURCE)
            self.assertEqual(status, 'APPLIED')
            self.assertEqual(backup.read_text(), SOURCE)
            self.assertEqual(p.stat().st_mode & 0o777, 0o750)
            self.assertIn(m.FLAGS, p.read_text())
            self.assertEqual(m.install(p, p.read_text())[0], 'ALREADY_INSTALLED')

    def test_concurrent_edit_refused(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'sync.sh'
            p.write_text(SOURCE + '# new content\n')
            with self.assertRaisesRegex(RuntimeError, 'concurrently'):
                m.install(p, SOURCE)

if __name__ == '__main__':
    unittest.main()
