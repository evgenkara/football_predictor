import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import unittest
import sys
import types

from p36_11_main_collector_archive_patch import (
    EXPECTED_OBSERVER_SHA256, apply_patch, propose,
)

SOURCE = '''import os
from fake_quota import DailyQuota

class ApiFootballClient:
    def __init__(self):
        self.session = object()
        self.quota = DailyQuota.from_environment()
        self.max_retries = 0

    def get(self, endpoint):
        return self.session
'''


class Tests(unittest.TestCase):
    def test_opt_in_off_by_default(self):
        status, source = propose(SOURCE)
        self.assertEqual(status, 'READY')
        self.assertEqual(propose(source)[0], 'ALREADY_INSTALLED')
        class Q:
            consumer = 'match_center'
            @classmethod
            def from_environment(cls):
                return cls()
        fake = types.ModuleType('fake_quota')
        fake.DailyQuota = Q
        with patch.dict(sys.modules, {'fake_quota': fake}):
            ns = {'__file__': '/fake/root/data_collector/api_football/client.py'}
            exec(source, ns)
            with patch.dict(os.environ, {}, clear=True):
                self.assertEqual(ns['ApiFootballClient']().quota.consumer, 'match_center')

    def test_only_one_flag_no_hook(self):
        _, source = propose(SOURCE)
        class Q:
            consumer = 'match_center'
            @classmethod
            def from_environment(cls): return cls()
        fake = types.ModuleType('fake_quota')
        fake.DailyQuota = Q
        with patch.dict(sys.modules, {'fake_quota':fake}):
            ns = {'__file__': '/fake/root/data_collector/api_football/client.py'}
            exec(source, ns)
            with patch.dict(os.environ, {'MAGICSCORE_P36_HTTP_OBSERVER':'1'}, clear=True):
                self.assertIsInstance(ns['ApiFootballClient'](), object)

    def test_wrong_consumer_rejected_before_import(self):
        _, source = propose(SOURCE)
        class Q:
            consumer = 'odds_m20'
            @classmethod
            def from_environment(cls): return cls()
        fake=types.ModuleType('fake_quota')
        fake.DailyQuota=Q
        with patch.dict(sys.modules, {'fake_quota':fake}):
            ns = {'__file__': '/fake/root/data_collector/api_football/client.py'}
            exec(source, ns)
            with patch.dict(os.environ, {
                'MAGICSCORE_P36_HTTP_OBSERVER':'1',
                'MAGICSCORE_P36_MAIN_HTTP_ARCHIVE':'1',
            }, clear=True):
                with self.assertRaisesRegex(RuntimeError, 'match_center'):
                    ns['ApiFootballClient']()

    def test_live_opt_in_attaches_once(self):
        _, source = propose(SOURCE)
        class Q:
            consumer = 'match_center'
            @classmethod
            def from_environment(cls): return cls()
        fake = types.ModuleType('fake_quota')
        fake.DailyQuota = Q
        hooked=[]
        archive=types.ModuleType('data_collector.api_football.immutable_http_observer')
        archive.install_response_observer=lambda c, p: hooked.append((c, p))
        with patch.dict(sys.modules, {'fake_quota': fake,
                                      'data_collector.api_football.immutable_http_observer': archive}):
            ns={'__file__':'/fake/root/data_collector/api_football/client.py'}
            exec(source, ns)
            with patch.dict(os.environ, {
                'MAGICSCORE_P36_HTTP_OBSERVER':'1',
                'MAGICSCORE_P36_MAIN_HTTP_ARCHIVE':'1',
            }, clear=True):
                c=ns['ApiFootballClient']()
        self.assertEqual(len(hooked),1)
        self.assertIs(hooked[0][0], c)
        self.assertIn('p36_11_api_football_main_http_observations',str(hooked[0][1]))

    def test_no_quota_assignment_refuses(self):
        with self.assertRaisesRegex(RuntimeError, 'quota assignment'):
            propose(SOURCE.replace('DailyQuota.from_environment()', 'None'))

    def test_session_must_be_first(self):
        bad = SOURCE.replace('        self.session = object()\n        self.quota = DailyQuota.from_environment()\n',
                             '        self.quota = DailyQuota.from_environment()\n        self.session = object()\n')
        with self.assertRaisesRegex(RuntimeError, 'self.session'):
            propose(bad)

    def test_unknown_patched_source_refused(self):
        with self.assertRaisesRegex(RuntimeError, 'unknown existing'):
            propose(SOURCE + '\n# MAGICSCORE_P36_MAIN_HTTP_ARCHIVE\n')

    def test_concurrent_client_change_refused(self):
        with TemporaryDirectory() as td:
            d=Path(td)
            client=d/'client.py'
            client.write_text(SOURCE+'\n# changed\n')
            observer=d/'immutable_http_observer.py'
            source_bytes=Path(__file__).with_name('p36_7_immutable_http_observer.py').read_bytes()
            import hashlib
            self.assertEqual(hashlib.sha256(source_bytes).hexdigest(),EXPECTED_OBSERVER_SHA256)
            with self.assertRaisesRegex(RuntimeError,'changed after preflight'):
                apply_patch(client,SOURCE.encode(),propose(SOURCE)[1],observer,source_bytes)
            self.assertFalse(observer.exists())

    def test_apply_creates_backup_and_module(self):
        with TemporaryDirectory() as td:
            d=Path(td)
            client=d/'client.py'; client.write_text(SOURCE)
            observer=d/'immutable_http_observer.py'
            content=Path(__file__).with_name('p36_7_immutable_http_observer.py').read_bytes()
            backup=apply_patch(client,SOURCE.encode(),propose(SOURCE)[1],observer,content)
            self.assertEqual(backup.read_text(),SOURCE)
            self.assertEqual(observer.read_bytes(),content)
            self.assertEqual(propose(client.read_text())[0],'ALREADY_INSTALLED')
            self.assertNotIn('MAGICSCORE_P36_MAIN_HTTP_ARCHIVE',backup.read_text())

if __name__=='__main__': unittest.main()
