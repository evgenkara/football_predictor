#!/usr/bin/env python3
"""Offline-only P15 precollect safety patch.
Does NOT contact provider, use Django/DB, modify manifest, or create receipts.
"""
from pathlib import Path
from tempfile import NamedTemporaryFile
import os
import shutil

p = Path('scripts/provider_audits/lfa_p15_shadow_v1.py')
s = p.read_text(encoding='utf-8')
old_label = "name = STAT_ALIASES.get(keyname(item.get('type')))"
new_label = "name = STAT_ALIASES.get(keyname(item.get('label') or item.get('type')))"
old_iter = "        for row in manifest['targets']:\n            mid = str(row['external_id'])"
new_iter = "        for row in fair_collect_order(manifest['targets']):\n            mid = str(row['external_id'])"
insert_before = "\ndef collect(root, shadow, manifest):\n"
new_helper = '''\ndef fair_collect_order(targets):
    """Round-robin the frozen cohort; preserve membership and manifest hash."""
    buckets = ('P10_ORIGINAL', 'P10_GROUP', 'P13_STRONG',
               'P13_ALIAS', 'P13_SHIFT')
    grouped = {bucket: [] for bucket in buckets}
    for row in targets:
        bucket = row.get('research_bucket')
        if bucket not in grouped:
            raise ValueError(f'Unknown research bucket: {bucket}')
        grouped[bucket].append(row)
    ordered = []
    for i in range(max(map(len, grouped.values()), default=0)):
        for bucket in buckets:
            if i < len(grouped[bucket]):
                ordered.append(grouped[bucket][i])
    assert len(ordered) == len(targets)
    return ordered

'''

if s.count(old_label) != 1 or s.count(old_iter) != 1 or s.count(insert_before) != 1:
    raise SystemExit('Refusing to patch: unexpected file content / already patched')
if "once = shadow / '.collect_once'" not in s:
    raise SystemExit('Refusing to patch: one-time quota lock absent')
if 'def fair_collect_order' in s:
    raise SystemExit('Already patched')

s2 = s.replace(old_label, new_label, 1)
s2 = s2.replace(old_iter, new_iter, 1)
s2 = s2.replace(insert_before, '\n' + new_helper + insert_before, 1)
compile(s2, str(p), 'exec')
b = p.with_suffix('.py.before_precollect_fix.bak')
if b.exists():
    raise SystemExit('Backup path already exists; no change made')
shutil.copy2(p, b)
# same filesystem atomic replace via os.replace, preserve original mode
with NamedTemporaryFile(mode='w', encoding='utf-8', dir=p.parent,
                        prefix='.lfa_p15_patch_', delete=False) as f:
    tmp = Path(f.name)
    f.write(s2)
try:
    os.chmod(tmp, p.stat().st_mode)
    os.replace(tmp, p)
finally:
    tmp.unlink(missing_ok=True)
print('PATCH OK: LFA label parser + frozen-cohort round-robin')
print('BACKUP:', b)
print('NO HTTP / NO DB WRITES / NO MANIFEST CHANGE')
