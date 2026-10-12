import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import p36_12_match_center_one_cycle as m


class Tests(unittest.TestCase):
    def test_fixture_ids_from_bulk_fixture(self):
        rows = [{'fixture': {'id': 12}, 'statistics': []},
                {'fixture': {'id': '13'}, 'events': []},
                {'fixture': {'id': None}}, {'bad': True}]
        result = m._fixture_ids_from_body({'endpoint': 'fixtures'}, {'response': rows})
        self.assertEqual(set(result), {'12', '13'})

    def test_wrong_endpoint_does_not_fake_fixture(self):
        self.assertEqual(m._fixture_ids_from_body({'endpoint': 'fixtures/events'},
                       {'response': [{'fixture': {'id': 12}}]}), {})

    def test_invalid_shape_does_not_match(self):
        self.assertEqual(m._fixture_ids_from_body({'endpoint': 'fixtures'},
                       {'response': 'not a list'}), {})

    def test_raw_fixture_envelope(self):
        fixture = {'fixture': {'id': 12}, 'league': {'id': 100}}
        self.assertEqual(m._raw_fixture({'response': [fixture]}), ('12', fixture))

    def test_raw_fixture_synthetic_non_fixture_rejected(self):
        self.assertEqual(m._raw_fixture({'response': [{'team': {'id': 12}}]}),
                         (None, None))

    def test_raw_fixture_multiblock_rejected(self):
        self.assertEqual(m._raw_fixture({'response': [{}, {}]}), (None, None))

    def test_snapshot_only_includes_archive(self):
        with tempfile.TemporaryDirectory() as root:
            p = Path(root)
            (p / '2026-10-11').mkdir()
            (p / '2026-10-11' / 'ok.json.gz').write_bytes(b'x')
            (p / '2026-10-11' / 'temp.tmp').write_bytes(b'y')
            self.assertEqual(len(m.snapshot(p)), 1)

    def test_reject_unexpected_script(self):
        with tempfile.TemporaryDirectory() as root:
            p = Path(root)
            (p / 'scripts').mkdir()
            script = p / 'scripts' / 'magicscore_match_center_sync.sh'
            script.write_text('#!/bin/bash\necho other service\n')
            with patch.object(m, 'ROOT', p), patch.object(m, 'SCRIPT', script), \
                 patch.object(m.Path, 'cwd', return_value=p), \
                 patch.object(m, 'LEDGER', p / 'quota.json'), \
                 patch.dict(os.environ, {'API_FOOTBALL_QUOTA_LEDGER': str(p / 'quota.json')}):
                with self.assertRaisesRegex(RuntimeError, 'Unexpected Match Center script'):
                    m.validate_source()

    def test_restore_timer_when_collector_throws(self):
        with tempfile.TemporaryDirectory() as root:
            p = Path(root)
            cmds = []
            def mock_run(args, **kwargs):
                cmds.append(args)
                if args[:2] == ['/bin/bash', str(p / 'script.sh')]:
                    raise subprocess.TimeoutExpired(args, 140)
                return subprocess.CompletedProcess(args, 0, '', '')
            with patch.object(m, 'ROOT', p), patch.object(m, 'REPORT_DIR', p / 'reports'), \
                 patch.object(m, 'SCRIPT', p / 'script.sh'), \
                 patch.object(m, 'ARCHIVE', p / 'archive'), \
                 patch.object(m, 'validate_source', return_value={'remaining': 7000}), \
                 patch.object(m, 'is_active', return_value=True), \
                 patch.object(m, 'wait_inactive'), \
                 patch.object(m.subprocess, 'run', side_effect=mock_run):
                with self.assertRaises(subprocess.TimeoutExpired):
                    m.run_live()
            self.assertIn(['sudo', 'systemctl', 'stop', m.TIMER], cmds)
            self.assertIn(['sudo', 'systemctl', 'start', m.TIMER], cmds)


if __name__ == '__main__':
    unittest.main()
