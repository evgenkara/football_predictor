#!/usr/bin/env python3
"""P36.7: opt-in, immutable HTTP RESPONSE evidence for API-Football.

This module is not an API collector. Importing it performs no I/O.
Attach with install_response_observer(client, archive_root) to an explicitly
selected ApiFootballClient *after* its initialization. OFF unless
MAGICSCORE_P36_HTTP_OBSERVER=1 is set. Existing quotas and client logic stay
unchanged. No requests, DB writes, timers, or production modifications here.

An installed requests response hook observes every transport response carried
by that client's Session, including HTTP errors, *before* client JSON parsing
or collector normalization. It stores exact received bytes, authenticated by
SHA256, as durable append-only .json.gz receipts. It does NOT observe cache
hits, connect errors without an HTTP response, or calls made by other clients.
"""
from __future__ import annotations

import argparse
import base64
from datetime import datetime, timezone
import gzip
import hashlib
import json
import os
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
import uuid

VERSION = 'p36.7-http-response-v1'
ENABLED_ENV = 'MAGICSCORE_P36_HTTP_OBSERVER'
API_HOST = 'v3.football.api-sports.io'
MAX_BODY_BYTES = 32 * 1024 * 1024
SAFE_QUERY_KEYS = frozenset({
    'id', 'ids', 'fixture', 'league', 'season', 'date', 'from', 'to',
    'last', 'next', 'live', 'team', 'page', 'bet', 'bookmaker',
    'timezone', 'round', 'type', 'status',
})
SAFE_RESPONSE_HEADERS = frozenset({
    'content-type', 'x-ratelimit-requests-remaining',
    'x-ratelimit-remaining', 'x-ratelimit-requests-limit',
    'x-ratelimit-limit',
})


def utcnow():
    return datetime.now(timezone.utc)


def _canonical(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True,
                      separators=(',', ':'), allow_nan=False).encode('utf-8')


def _safe_request_info(response):
    req = getattr(response, 'request', None)
    if req is None or not getattr(req, 'url', None):
        raise ValueError('Missing prepared HTTP request: cannot attest endpoint')
    parsed = urlsplit(req.url)
    if parsed.scheme != 'https' or parsed.hostname != API_HOST or parsed.port not in (None, 443):
        raise ValueError('Unexpected API destination: response not archived')
    if parsed.username or parsed.password:
        raise ValueError('Credential-bearing URL refused')
    endpoint = parsed.path.removeprefix('/')
    if not endpoint or len(endpoint) > 200:
        raise ValueError('Unrecognized endpoint path')
    # Provider credentials and arbitrary query parameters are never retained.
    parsed_query = parse_qs(parsed.query, keep_blank_values=True)
    params = {}
    for k, values in sorted(parsed_query.items()):
        if k in SAFE_QUERY_KEYS:
            if len(values) > 10 or any(len(v) > 256 for v in values):
                raise ValueError('Oversized whitelisted request parameter')
            params[k] = values if len(values) > 1 else values[0]
    method = getattr(req, 'method', None)
    if method != 'GET':
        raise ValueError('Only observed GET responses supported')
    return endpoint, params


def _write_once_gzip(archive_root: Path, observation: dict) -> Path:
    """Write fsynced temp; publish by hard link (never replace); fsync dir."""
    now = datetime.fromisoformat(observation['observed_at_utc'])
    if now.tzinfo is None:
        raise ValueError('Observation timestamp must be aware')
    day_dir = archive_root / now.astimezone(timezone.utc).date().isoformat()
    day_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    if day_dir.is_symlink():
        raise ValueError('Refusing symlink archive directory')
    name = now.strftime('%Y%m%dT%H%M%S%fZ') + '_' + uuid.uuid4().hex + '.json.gz'
    target = day_dir / name
    temp = day_dir / ('.' + name + '.tmp')
    encoded = gzip.compress(_canonical(observation), compresslevel=6, mtime=0)
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    published = False
    try:
        with os.fdopen(fd, 'wb') as out:
            out.write(encoded)
            out.flush()
            os.fsync(out.fileno())
        os.link(temp, target)  # O_EXCL semantics: cannot overwrite old receipt
        published = True
        dirfd = os.open(day_dir, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(dirfd)
        finally:
            os.close(dirfd)
        return target
    finally:
        temp.unlink(missing_ok=True)
        if not published and target.exists():
            # Never alter an existing receipt; caller will fail closed.
            pass


def capture_response(response, archive_root: Path, *, now=None) -> Path:
    """Archive one real requests.Response, no artificial subresource envelopes."""
    endpoint, params = _safe_request_info(response)
    body = response.content  # materialize exact response body before timestamp
    if not isinstance(body, bytes) or len(body) > MAX_BODY_BYTES:
        raise ValueError('Body missing or exceeds bounded archive size')
    observed = now if now is not None else utcnow()
    if observed.tzinfo is None:
        raise ValueError('Naive observation timestamp')
    observed = observed.astimezone(timezone.utc)
    # Only an explicit header allowlist: no Authorization or API key header.
    headers = {k.lower(): str(v)[:256] for k, v in response.headers.items()
               if k.lower() in SAFE_RESPONSE_HEADERS}
    status = response.status_code
    if type(status) is not int or not 100 <= status <= 599:
        raise ValueError('Invalid HTTP status')
    observation = {
        'schema': VERSION,
        'kind': 'API_FOOTBALL_HTTP_RESPONSE',
        'observed_at_utc': observed.isoformat(),
        'evidence': 'HTTP_BODY_RECEIVED_AT_OR_BEFORE_OBSERVED_AT',
        'request': {'method': 'GET', 'endpoint': endpoint, 'parameters': params},
        'http_status': status,
        'response_headers': headers,
        'body_sha256': hashlib.sha256(body).hexdigest(),
        'body_size_bytes': len(body),
        'body_base64': base64.b64encode(body).decode('ascii'),
        'source': 'requests.Session response hook; opt-in only',
        'causal_policy': 'NEEDS_FIXTURE_ID_AND_KICKOFF_RESOLUTION_BEFORE_MODEL_USE',
    }
    return _write_once_gzip(Path(archive_root), observation)


def install_response_observer(client, archive_root: Path):
    """Attach to one chosen ApiFootballClient; disabled by default.

    Returns observer callback and selected root. A failed write raises and
    prevents the collector from consuming the response as if it were archived.
    """
    if os.environ.get(ENABLED_ENV) != '1':
        raise RuntimeError(f'Observer disabled; set {ENABLED_ENV}=1 explicitly')
    session = getattr(client, 'session', None)
    if session is None or not isinstance(getattr(session, 'hooks', None), dict):
        raise TypeError('Client does not expose a requests.Session with hooks')
    if getattr(session, '_magicscore_p36_observer', False):
        raise RuntimeError('Observer already installed on this client session')
    root = Path(archive_root)
    if root.is_symlink():
        raise ValueError('Archive root cannot be a symlink')
    if not root.is_absolute():
        raise ValueError('Archive path must be absolute')

    def observer(response, *args, **kwargs):
        capture_response(response, root)
        return response

    session.hooks.setdefault('response', []).append(observer)
    session._magicscore_p36_observer = True
    return observer


def verify_receipt(path: Path):
    """Check original transport bytes and the stored metadata schema."""
    path = Path(path)
    if not path.name.endswith('.json.gz'):
        raise ValueError('Unknown receipt extension')
    with gzip.open(path, 'rb') as stream:
        data = json.loads(stream.read())
    if data.get('schema') != VERSION:
        raise ValueError('Unknown receipt version')
    body = base64.b64decode(data['body_base64'], validate=True)
    if len(body) != data['body_size_bytes']:
        raise ValueError('Receipt body size mismatch')
    if hashlib.sha256(body).hexdigest() != data['body_sha256']:
        raise ValueError('Receipt body SHA256 mismatch')
    if datetime.fromisoformat(data['observed_at_utc']).tzinfo is None:
        raise ValueError('No timestamp timezone')
    if data['kind'] != 'API_FOOTBALL_HTTP_RESPONSE':
        raise ValueError('Unsupported evidence kind')
    return data, body


def demo(root: Path):
    """Demonstrate two immutable HTTP response observations WITHOUT HTTP."""
    from requests import Request, Response

    def fake(body):
        response = Response()
        response.status_code = 200
        response._content = body
        response.headers['Content-Type'] = 'application/json'
        response.headers['x-ratelimit-requests-remaining'] = '1000'
        response.request = Request('GET', 'https://' + API_HOST + '/fixtures',
                                   params={'id': '1493180'},
                                   headers={'x-apisports-key': 'NEVER_STORE_ME'}).prepare()
        return response

    a = capture_response(fake(b'{"response":[]}'), root)
    b = capture_response(fake(b'{"response":[{"fixture":{"id":1493180}}]}'), root)
    assert a != b
    aa, body1 = verify_receipt(a)
    bb, body2 = verify_receipt(b)
    assert body1 != body2
    assert 'NEVER_STORE_ME' not in gzip.decompress(a.read_bytes()).decode()
    assert 'NEVER_STORE_ME' not in gzip.decompress(b.read_bytes()).decode()
    print('P36.7 DEMO PASS: 2 distinct immutable receipts')
    print('FIRST:', a)
    print('SECOND:', b)
    print('HTTP 0 / DB 0 / QUOTA 0 / PRODUCTION CLIENT UNCHANGED')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='mode', required=True)
    d = sub.add_parser('demo', help='simulate two HTTP responses; NO HTTP')
    d.add_argument('--root', type=Path, required=True)
    v = sub.add_parser('verify', help='verify all immutable receipts; NO HTTP')
    v.add_argument('--root', type=Path, required=True)
    args = parser.parse_args()
    if args.mode == 'demo':
        demo(args.root.resolve())
    elif args.mode == 'verify':
        files = sorted(args.root.glob('*/*.json.gz')) if args.root.exists() else []
        for fp in files:
            verify_receipt(fp)
        print(f'P36.7 VERIFIED_RECEIPTS: {len(files)}')
        print('HTTP 0 / DB 0 / QUOTA 0')


if __name__ == '__main__':
    main()
