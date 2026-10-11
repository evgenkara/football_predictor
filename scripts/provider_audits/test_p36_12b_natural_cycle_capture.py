import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from datetime import datetime, timezone

import p36_12b_natural_cycle_capture as m


class NaturalCycleTests(unittest.TestCase):
    def test_dropin_flags_only(self):
        self.assertIn('Environment="MAGICSCORE_P36_MAIN_HTTP_ARCHIVE=1"', m.CONTENT)
        self.assertIn('Environment="MAGICSCORE_P36_HTTP_OBSERVER=1"', m.CONTENT)
        self.assertNotIn('ExecStart=', m.CONTENT)
        self.assertNotIn('API_FOOTBALL_QUOTA', m.CONTENT)

    def test_no_changes_without_live(self):
        with patch.object(m, 'safe_unit_state', return_value={'timer_active': True}), \
                patch.object(m, 'observe') as live:
            with patch('sys.argv', ['script', '--minutes', '10']):
                self.assertEqual(m.main(), 0)
            live.assert_not_called()

    def test_writes_only_runtime_dropin(self):
        self.assertEqual(m.DROPIN.parent.as_posix(),
                         '/run/systemd/system/magicscore-match-center-sync.service.d')

    def test_observation_on_error_rolls_back(self):
        calls = []
        def install():
            calls.append('install')
            raise RuntimeError('install failed')
        def remove():
            calls.append('remove')
        with patch.object(m.subprocess, 'run'), \
                patch.object(m, 'service_busy', return_value=False), \
                patch.object(m, 'safe_unit_state', return_value={'timer_active': True}), \
                patch.object(m, 'snapshots', return_value=set()), \
                patch.object(m, 'install_dropin', side_effect=install), \
                patch.object(m, 'remove_dropin', side_effect=remove):
            with self.assertRaisesRegex(RuntimeError, 'install failed'):
                m.observe(1, 1)
        self.assertEqual(calls, ['install', 'remove'])

    def test_sigterm_handler_is_installed(self):
        with patch.object(m, 'safe_unit_state', return_value={'timer_active': True}), \
                patch.object(m, 'observe', return_value=0), \
                patch.object(m.signal, 'signal') as signal_mock:
            with patch('sys.argv', ['script', '--live', '--minutes', '1']):
                self.assertEqual(m.main(), 0)
            self.assertTrue(signal_mock.called)

    def test_archive_snapshot_excludes_tmp(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp) / '2026-10-11'
            d.mkdir()
            (d / 'one.json.gz').write_bytes(b'fake')
            (d / '.incomplete.tmp').write_bytes(b'fake')
            with patch.object(m, 'ARCHIVE', Path(tmp)):
                self.assertEqual(len(m.snapshots()), 1)

    def test_source_requires_active_timer(self):
        with patch.object(m, 'ROOT', Path('/data/projects/football_predictor')), \
                patch.object(m.Path, 'cwd', return_value=Path('/data/projects/football_predictor')), \
                patch.object(m, 'active', return_value=False):
            with self.assertRaisesRegex(RuntimeError, 'timer not active'):
                m.safe_unit_state()

    def test_never_starts_extra_collector(self):
        source = Path(m.__file__).read_text()
        self.assertNotIn("'systemctl', 'start', UNIT", source)
        self.assertNotIn("'systemctl', 'stop', TIMER", source)

    def test_detects_busy_oneshot_states(self):
        with patch.object(m, 'run') as mock:
            mock.return_value.stdout = 'activating\n'
            self.assertTrue(m.service_busy())
            mock.return_value.stdout = 'inactive\n'
            self.assertFalse(m.service_busy())

if __name__ == '__main__':
    unittest.main()
