import unittest
from contextlib import contextmanager
from tempfile import TemporaryDirectory
from pathlib import Path
from p36_10b_quota_header_guard_patch import propose, hold_release_plan, atomic_patch

SOURCE = '''
from contextlib import contextmanager
from tempfile import TemporaryDirectory
from pathlib import Path
class QuotaPaused(Exception):
    def __init__(self, kind, remaining):
        self.kind, self.remaining = kind, remaining

class DailyQuota:
    def __init__(self):
        self.consumer = 'match_center'
        self.limits = {'match_center': 650, 'odds': 600, 'odds_retry': 1800, 'odds_m20': 1200}
        self.doc = {'day': '2026-10-11', 'remaining': 7500, 'used': {}}
    @contextmanager
    def state(self):
        yield self.doc
    def charge(self, reserve):
        with self.state() as state:
            used = state['used'].get(self.consumer, 0)
            if used >= self.limits[self.consumer]:
                raise QuotaPaused('consumer_daily_budget', state['remaining'])
            protected = 500
            protected_consumers = ('odds', 'odds_retry', 'odds_m20')
            for consumer in protected_consumers:
                if consumer != self.consumer:
                    protected += max(0, self.limits.get(consumer, 0) - state['used'].get(consumer, 0))
            if state['remaining'] <= max(reserve, protected):
                raise QuotaPaused('daily_reserve', state['remaining'])
            state['used'][self.consumer] = used + 1
            state['remaining'] -= 1
            return state['day'], state['remaining']
    def observe(self, day, remaining):
        with self.state() as state:
            if state['day'] == day and remaining is not None:
                state['remaining'] = min(state['remaining'], max(0, remaining))
            return state['remaining']
'''


def instance():
    status, source = propose(SOURCE)
    assert status == 'READY'
    ns = {}
    exec(compile(source, '<isolated quota test>', 'exec'), ns)
    return ns['DailyQuota'](), ns['QuotaPaused']


class Tests(unittest.TestCase):
    def test_atomic_patch_backup_and_result(self):
        with TemporaryDirectory() as td:
            target = Path(td) / 'quota.py'
            original = SOURCE.encode('utf-8')
            target.write_bytes(original)
            _, updated = propose(SOURCE)
            backup = atomic_patch(target, original, updated)
            self.assertEqual(backup.read_bytes(), original)
            self.assertEqual(target.read_text(), updated)
            self.assertEqual(propose(target.read_text())[0], 'ALREADY_GUARDED')

    def test_atomic_patch_detects_concurrent_change(self):
        with TemporaryDirectory() as td:
            target = Path(td) / 'quota.py'
            target.write_text(SOURCE + '\n# changed\n')
            _, updated = propose(SOURCE)
            with self.assertRaises(RuntimeError):
                atomic_patch(target, SOURCE.encode('utf-8'), updated)

    def test_patch_idempotent(self):
        status, source = propose(SOURCE)
        self.assertEqual(status, 'READY')
        self.assertEqual(propose(source)[0], 'ALREADY_GUARDED')

    def test_fail_closed_for_unrecognized_version(self):
        with self.assertRaises(RuntimeError):
            propose(SOURCE.replace('max(0, remaining)', 'max(5, remaining)'))

    def test_stale_old_day_header_cannot_poison_new_day(self):
        q, Pause = instance()
        day, _ = q.charge(500)
        self.assertEqual(q.observe(day, 1003), 7499)
        self.assertEqual(q.doc['quota_header_hold']['reported_remaining'], 1003)
        self.assertEqual(q.doc['used']['match_center'], 1)
        with self.assertRaises(Pause) as caught:
            q.charge(500)
        self.assertEqual(caught.exception.kind, 'provider_header_anomaly')
        self.assertEqual(q.doc['used']['match_center'], 1)

    def test_normal_header_with_external_usage(self):
        q, _ = instance()
        day, _ = q.charge(500)
        self.assertEqual(q.observe(day, 7376), 7376)
        self.assertNotIn('quota_header_hold', q.doc)
        q.charge(500)
        self.assertEqual(q.doc['remaining'], 7375)

    def test_small_drop_monotonic(self):
        q, _ = instance()
        day, _ = q.charge(500)
        self.assertEqual(q.observe(day, 7300), 7300)
        self.assertEqual(q.observe(day, 7350), 7300)

    def test_bad_header_fails_closed(self):
        q, Pause = instance()
        day, _ = q.charge(500)
        q.observe(day, -1)
        with self.assertRaises(Pause):
            q.charge(500)
        self.assertEqual(q.doc['remaining'], 7499)

    def test_missing_header_no_hold(self):
        q, _ = instance()
        day, _ = q.charge(500)
        self.assertEqual(q.observe(day, None), 7499)
        self.assertNotIn('quota_header_hold', q.doc)

    def test_old_day_response_ignored(self):
        q, _ = instance()
        q.charge(500)
        self.assertEqual(q.observe('2026-10-10', 1003), 7499)
        self.assertNotIn('quota_header_hold', q.doc)

    def test_release_plan_requires_active_hold(self):
        before = {'day': '2026-10-11', 'remaining': 7499, 'used': {'match_center': 1}}
        with self.assertRaises(RuntimeError):
            hold_release_plan(before, before, 7376, {'match_center':650,'odds':600,'odds_retry':1800,'odds_m20':1200})

    def test_release_plan_keeps_buffer_and_parallel_charges(self):
        limits={'match_center':650,'odds':600,'odds_retry':1800,'odds_m20':1200}
        before={'day':'2026-10-11','remaining':7499,'used':{'match_center':1},'quota_header_hold':{'day':'2026-10-11'}}
        latest={'day':'2026-10-11','remaining':7497,'used':{'match_center':3},'quota_header_hold':{'day':'2026-10-11'}}
        result = hold_release_plan(before, latest, 7376, limits)
        self.assertEqual(result['new_local_charges_during_check'],2)
        self.assertEqual(result['candidate_remaining'], 7274)


if __name__ == '__main__':
    unittest.main()
