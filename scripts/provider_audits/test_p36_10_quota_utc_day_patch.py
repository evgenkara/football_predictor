import unittest
from datetime import datetime, timezone, timedelta
from p36_10_quota_utc_day_patch import propose, quota_day_assignments


class TestUtcRolloverGuard(unittest.TestCase):
    def source(self, expression):
        return '''from contextlib import contextmanager
class DailyQuota:
    @contextmanager
    def state(self):
        day = ''' + expression + '''
        yield {'day': day, 'remaining': 7500, 'used': {}}
'''

    def test_local_datetime_detected(self):
        status, out, old = propose(self.source('datetime.now().date().isoformat()'))
        self.assertEqual(status, 'LOCAL_TIME_FOUND')
        self.assertIn('day = _api_football_quota_utc_day()', out)
        self.assertIn('def _api_football_quota_utc_day', out)

    def test_local_date_detected(self):
        self.assertEqual(propose(self.source('date.today().isoformat()'))[0], 'LOCAL_TIME_FOUND')

    def test_local_strftime_detected(self):
        self.assertEqual(propose(self.source("datetime.now().strftime('%Y-%m-%d')"))[0], 'LOCAL_TIME_FOUND')

    def test_utc_already_correct_refuses(self):
        status, out, _ = propose(self.source('datetime.now(timezone.utc).date().isoformat()'))
        self.assertEqual(status, 'MANUAL_REVIEW')

    def test_unknown_helper_refuses(self):
        status, out, _ = propose(self.source('some_day_function()'))
        self.assertEqual(status, 'MANUAL_REVIEW')

    def test_idempotent_with_helper(self):
        _, out, _ = propose(self.source('date.today().isoformat()'))
        self.assertEqual(propose(out)[0], 'ALREADY_PATCHED')

    def test_kyiv_midnight_not_utc_midnight(self):
        _, out, _ = propose(self.source('date.today().isoformat()'))
        namespace = {}
        exec(compile(out, '<quota-test>', 'exec'), namespace)
        helper = namespace['_api_football_quota_utc_day']
        kyiv_midnight = datetime(2026, 10, 11, 0, 30, tzinfo=timezone(timedelta(hours=3)))
        self.assertEqual(helper(kyiv_midnight), '2026-10-10')
        self.assertEqual(helper(datetime(2026, 10, 11, 0, 0, tzinfo=timezone.utc)), '2026-10-11')
        with self.assertRaises(ValueError):
            helper(datetime(2026, 10, 11, 0, 0))

    def test_two_day_assignments_rejected(self):
        s = self.source('date.today().isoformat()').replace('yield', 'day = another()\n        yield')
        with self.assertRaises(ValueError):
            propose(s)


if __name__ == '__main__':
    unittest.main()
