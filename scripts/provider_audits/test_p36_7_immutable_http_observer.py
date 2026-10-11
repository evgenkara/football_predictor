"""P36.7 test suite: all offline, never opens transport or a DB."""
import base64
import gzip
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from requests import Request, Response
from p36_7_immutable_http_observer import (
    API_HOST, ENABLED_ENV, capture_response, install_response_observer,
    verify_receipt, demo,
)


def fake(body=b'{"response":[]}', status=200,
         url='https://v3.football.api-sports.io/fixtures?ids=1,2',
         headers=None):
    resp = Response()
    resp._content = body
    resp.status_code = status
    resp.request = Request('GET', url, headers={
        'x-apisports-key': 'SECRET-API-KEY',
    }).prepare()
    resp.headers.update(headers or {'content-type': 'application/json',
                                    'Set-Cookie': 'HIDDEN-COOKIE'})
    return resp


class DummySession:
    def __init__(self):
        self.hooks = {'response': []}


class DummyClient:
    def __init__(self):
        self.session = DummySession()


class P367Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / 'archive'

    def test_distinct_responses_never_overwrite(self):
        a = capture_response(fake(b'{"response":[]}'), self.root)
        before = a.read_bytes()
        b = capture_response(fake(b'{"response":[1]}'), self.root)
        self.assertNotEqual(a, b)
        self.assertEqual(before, a.read_bytes())
        self.assertEqual(len(list(self.root.glob('*/*.json.gz'))), 2)
        self.assertEqual(verify_receipt(b)[1], b'{"response":[1]}')

    def test_http_error_preserved(self):
        p = capture_response(fake(b'{"errors":{"fixture":"Missing"}}', 404), self.root)
        data, body = verify_receipt(p)
        self.assertEqual(data['http_status'], 404)
        self.assertEqual(data['request']['endpoint'], 'fixtures')

    def test_credentials_and_cookie_never_logged(self):
        r = fake(url='https://' + API_HOST + '/fixtures?id=99&api_key=SECRET&search=private')
        p = capture_response(r, self.root)
        data, _ = verify_receipt(p)
        txt = gzip.decompress(p.read_bytes()).decode()
        self.assertNotIn('SECRET', txt)
        self.assertNotIn('HIDDEN-COOKIE', txt)
        self.assertNotIn('private', txt)
        self.assertEqual(data['request']['parameters'], {'id': '99'})

    def test_bad_host_denied_no_write(self):
        with self.assertRaises(ValueError):
            capture_response(fake(url='https://example.com/fixtures?id=1'), self.root)
        self.assertFalse(self.root.exists())

    def test_body_tampering_detected(self):
        p = capture_response(fake(), self.root)
        data = json.loads(gzip.decompress(p.read_bytes()))
        data['body_base64'] = base64.b64encode(b'changed').decode()
        p.write_bytes(gzip.compress(json.dumps(data).encode()))
        with self.assertRaises(ValueError):
            verify_receipt(p)

    def test_off_by_default_and_hook_once(self):
        client = DummyClient()
        with patch.dict(os.environ, {ENABLED_ENV: '0'}):
            with self.assertRaises(RuntimeError):
                install_response_observer(client, self.root.resolve())
        with patch.dict(os.environ, {ENABLED_ENV: '1'}):
            hook = install_response_observer(client, self.root.resolve())
            self.assertEqual(len(client.session.hooks['response']), 1)
            with self.assertRaises(RuntimeError):
                install_response_observer(client, self.root.resolve())
            resp = fake()
            self.assertIs(hook(resp), resp)
            self.assertEqual(len(list(self.root.glob('*/*.json.gz'))), 1)

    def test_reject_relative_root(self):
        with patch.dict(os.environ, {ENABLED_ENV: '1'}):
            with self.assertRaises(ValueError):
                install_response_observer(DummyClient(), Path('relative'))

    def test_demo_no_transport(self):
        demo(self.root)
        self.assertEqual(len(list(self.root.glob('*/*.json.gz'))), 2)

    def test_import_wont_trigger_request(self):
        import p36_7_immutable_http_observer as mod
        self.assertIsNotNone(mod.capture_response)


if __name__ == '__main__':
    unittest.main()
