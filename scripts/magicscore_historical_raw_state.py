#!/usr/bin/env python3
"""Crash-safe independent cursor for the historical RAW Product Sync sender.

No Django or provider calls. The sender alone controls remote transport.
"""
import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile

ACK = 'PRODUCT_SYNC_ACK schema=5 kind=live_delta_v1 result=success'
MARKER = re.compile(r'^CONTROL_REMOTE_LOG started=(\d+) mtime=(\d+) before=([0-9a-f]{64}) after=([0-9a-f]{64})$', re.M)


def load(path, lane):
    if not path.exists():
        return {'version': 1, 'lane': lane, 'cursor': 0, 'cycle': 0,
                'acked_batches': 0, 'acked_rows': 0, 'next_scan_at': None}
    value = json.loads(path.read_text(encoding='utf-8'))
    if value.get('version') != 1 or value.get('lane') != lane:
        raise ValueError('invalid checkpoint version or lane')
    for key in ('cursor', 'cycle', 'acked_batches', 'acked_rows'):
        if type(value.get(key)) is not int or value[key] < 0:
            raise ValueError('invalid checkpoint field ' + key)
    return value


def write_atomic(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=path.name+'.', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(value, f, sort_keys=True)
            f.write('\n')
            f.flush()
            os.fsync(f.fileno())
        os.chmod(temp, 0o600)
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def confirm(meta, packet_path, log_text, state):
    if meta.get('version') != 1 or meta.get('lane') != state['lane'] or meta.get('eof') is not False:
        raise ValueError('wrong lane or empty packet')
    if type(meta.get('from')) is not int or meta['from'] != state['cursor']:
        raise ValueError('cursor has changed')
    if type(meta.get('through')) is not int or meta['through'] <= state['cursor']:
        raise ValueError('non-forward progress')
    ids = meta.get('ids')
    if not isinstance(ids, list) or not 1 <= len(ids) <= 20 or any(type(x) is not int or x <= 0 for x in ids):
        raise ValueError('invalid match selection')
    if len(ids) != len(set(ids)):
        raise ValueError('duplicate match ID')
    if type(meta.get('raw_rows')) is not int or meta['raw_rows'] < 1:
        raise ValueError('empty raw packet')
    packet_sha = hashlib.sha256(packet_path.read_bytes()).hexdigest()
    if meta.get('packet_sha256') != packet_sha:
        raise ValueError('packet checksum mismatch')
    markers = MARKER.findall(log_text)
    if len(markers) != 1:
        raise ValueError('missing/ambiguous importer invocation marker')
    started, mtime, before, after = markers[0]
    if int(mtime) < int(started) or before == after:
        raise ValueError('stale importer log')
    if sum(line.strip() == ACK for line in log_text.splitlines()) != 1:
        raise ValueError('missing or ambiguous schema-5 ACK')
    result = dict(state)
    result.update(cursor=meta['through'], next_scan_at=None,
                  acked_batches=state['acked_batches']+1,
                  acked_rows=state['acked_rows']+meta['raw_rows'],
                  last_packet_sha256=packet_sha,
                  last_ids=ids,
                  last_ack_at=datetime.now(timezone.utc).isoformat())
    return result


def main():
    p = argparse.ArgumentParser()
    p.add_argument('action', choices=('next', 'ack', 'eof', 'show'))
    p.add_argument('--lane', required=True, choices=('recent', 'archive'))
    p.add_argument('--state', type=Path, required=True)
    p.add_argument('--meta', type=Path)
    p.add_argument('--packet', type=Path)
    p.add_argument('--log', type=Path)
    a = p.parse_args()
    state = load(a.state, a.lane)
    now = datetime.now(timezone.utc)
    if a.action == 'show':
        print(json.dumps(state, sort_keys=True))
    elif a.action == 'next':
        deadline = state.get('next_scan_at')
        if deadline and datetime.fromisoformat(deadline) > now:
            print('WAIT')
            return
        if deadline:
            state['cursor'] = 0
            state['next_scan_at'] = None
            state['cycle'] += 1
            write_atomic(a.state, state)
        print(state['cursor'])
    else:
        if not a.meta:
            p.error('--meta required')
        meta = json.loads(a.meta.read_text(encoding='utf-8'))
        if a.action == 'eof':
            if meta.get('eof') is not True or meta.get('ids') != [] or meta.get('lane') != a.lane or meta.get('from') != state['cursor']:
                raise ValueError('invalid EOF proof')
            state['next_scan_at'] = (now + timedelta(hours=24 if a.lane == 'recent' else 168)).isoformat()
            write_atomic(a.state, state)
            print('HISTORY_QUEUE=EOF')
        else:
            if not (a.packet and a.log):
                p.error('--packet and --log required')
            state = confirm(meta, a.packet, a.log.read_text(encoding='utf-8'), state)
            write_atomic(a.state, state)
            print('HISTORY_QUEUE=ACKED cursor=' + str(state['cursor']))


if __name__ == '__main__':
    main()
