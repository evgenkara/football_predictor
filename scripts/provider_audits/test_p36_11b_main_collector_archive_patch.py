import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import types
import unittest
from unittest.mock import patch

from p36_11b_main_collector_archive_patch import propose, apply_patch


SOURCE_LATE_SESSION = '''import os
from fake_quota import DailyQuota

class ApiFootballClient:
    def __init__(self):
        self.quota = DailyQuota.from_environment()
        self.daily_remaining = 7500
        self.session = object()
        self.max_retries = 0

    def get(self, endpoint):
        return self.session
'''
SOURCE_EARLY_SESSION = SOURCE_LATE_SESSION.replace(
    '        self.quota = DailyQuota.from_environment()\n        self.daily_remaining = 7500\n        self.session = object()\n',
    '        self.session = object()\n        self.quota = DailyQuota.from_environment()\n        self.daily_remaining = 7500\n')

class Tests(unittest.TestCase):
    def test_late_session_supported(self):
        s, out = propose(SOURCE_LATE_SESSION)
        self.assertEqual(s,'READY')
        self.assertLess(out.index('self.session = object()'), out.index('# P36.11B:'))
        self.assertEqual(propose(out)[0], 'ALREADY_INSTALLED')

    def test_early_session_supported(self):
        self.assertEqual(propose(SOURCE_EARLY_SESSION)[0], 'READY')

    def test_off_by_default(self):
        _, out = propose(SOURCE_LATE_SESSION)
        fake = types.ModuleType('fake_quota')
        class Q:
            consumer = 'match_center'
            @classmethod
            def from_environment(cls): return cls()
        fake.DailyQuota = Q
        with patch.dict(sys.modules, {'fake_quota':fake}):
            ns = {'__file__':'/tmp/repo/data_collector/api_football/client.py'}
            exec(out, ns)
            with patch.dict(os.environ, {}, clear=True):
                self.assertEqual(ns['ApiFootballClient']().daily_remaining, 7500)

    def test_hook_attached_after_completed_init(self):
        _, out = propose(SOURCE_LATE_SESSION)
        fake = types.ModuleType('fake_quota')
        class Q:
            consumer = 'match_center'
            @classmethod
            def from_environment(cls): return cls()
        fake.DailyQuota=Q
        observer = types.ModuleType('data_collector.api_football.immutable_http_observer')
        captured=[]
        observer.install_response_observer=lambda client, path: captured.append((client, path, client.max_retries))
        with patch.dict(sys.modules, {'fake_quota':fake, 'data_collector.api_football.immutable_http_observer':observer}):
            ns = {'__file__':'/tmp/repo/data_collector/api_football/client.py'}
            exec(out, ns)
            with patch.dict(os.environ, {'MAGICSCORE_P36_HTTP_OBSERVER':'1', 'MAGICSCORE_P36_MAIN_HTTP_ARCHIVE':'1'}, clear=True):
                c = ns['ApiFootballClient']()
        self.assertEqual(len(captured),1)
        self.assertIs(captured[0][0], c)
        self.assertEqual(captured[0][2], 0)

    def test_wrong_consumer_rejected(self):
        _, out = propose(SOURCE_LATE_SESSION)
        fake = types.ModuleType('fake_quota')
        class Q:
            consumer = 'odds_m20'
            @classmethod
            def from_environment(cls): return cls()
        fake.DailyQuota=Q
        with patch.dict(sys.modules, {'fake_quota':fake}):
            ns={'__file__':'/tmp/repo/data_collector/api_football/client.py'}
            exec(out,ns)
            with patch.dict(os.environ, {'MAGICSCORE_P36_HTTP_OBSERVER':'1','MAGICSCORE_P36_MAIN_HTTP_ARCHIVE':'1'},clear=True):
                with self.assertRaisesRegex(RuntimeError,'match_center'):
                    ns['ApiFootballClient']()

    def test_reject_conditional_session(self):
        s=SOURCE_LATE_SESSION.replace('        self.session = object()','        if True:\n            self.session = object()')
        with self.assertRaisesRegex(RuntimeError,'unconditional self.session'):
            propose(s)

    def test_reject_return(self):
        s=SOURCE_LATE_SESSION.replace('        self.max_retries = 0','        self.max_retries = 0\n        return')
        with self.assertRaisesRegex(RuntimeError,'early return'):
            propose(s)

    def test_reject_transport_in_init(self):
        s=SOURCE_LATE_SESSION.replace('        self.max_retries = 0','        self.max_retries = 0\n        self.get("fixtures")')
        with self.assertRaisesRegex(RuntimeError,'transport'):
            propose(s)

    def test_reject_existing_old_hook(self):
        with self.assertRaisesRegex(RuntimeError,'existing P36.11'):
            propose(SOURCE_LATE_SESSION+'\n# MAGICSCORE_P36_MAIN_HTTP_ARCHIVE\n')

    def test_reject_no_shared_quota(self):
        s=SOURCE_LATE_SESSION.replace('DailyQuota.from_environment()', 'None')
        with self.assertRaisesRegex(RuntimeError,'shared DailyQuota'):
            propose(s)

    def test_backup_and_observer_install(self):
        from p36_11b_main_collector_archive_patch import EXPECTED_OBSERVER_SHA256
        import hashlib
        with TemporaryDirectory() as d:
            p=Path(d); client=p/'client.py'; client.write_text(SOURCE_LATE_SESSION)
            observer=p/'immutable_http_observer.py'
            obs=Path(__file__).with_name('p36_7_immutable_http_observer.py').read_bytes()
            self.assertEqual(hashlib.sha256(obs).hexdigest(), EXPECTED_OBSERVER_SHA256)
            backup=apply_patch(client, SOURCE_LATE_SESSION.encode(), propose(SOURCE_LATE_SESSION)[1], observer, obs)
            self.assertEqual(backup.read_text(), SOURCE_LATE_SESSION)
            self.assertEqual(observer.read_bytes(), obs)
            self.assertEqual(propose(client.read_text())[0],'ALREADY_INSTALLED')

    def test_concurrent_change_refuses(self):
        with TemporaryDirectory() as d:
            p=Path(d); client=p/'client.py'; client.write_text(SOURCE_LATE_SESSION+'\n# changed')
            obs=Path(__file__).with_name('p36_7_immutable_http_observer.py').read_bytes()
            observer=p/'immutable_http_observer.py'
            with self.assertRaisesRegex(RuntimeError,'changed after preflight'):
                apply_patch(client, SOURCE_LATE_SESSION.encode(), propose(SOURCE_LATE_SESSION)[1], observer, obs)
            self.assertFalse(observer.exists())

if __name__ == '__main__': unittest.main()
