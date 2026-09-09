"""Offline audit regressions; no Django, database or provider."""
import unittest
from scripts.audit_bv002a2_logs import daily_budget, parse_runs


class AuditTests(unittest.TestCase):
    def test_missing_failed_attempt_is_not_zero_and_incomplete_run_excluded(self):
        text = '''PIPELINE START: 2026-09-03T03:20:07+03:00
RECENT SYNC | attempt 1
RECENT SYNC | attempt 2
Requests: 2
API-FOOTBALL PREDICTIONS | attempt 1
API requests: 4
API-FOOTBALL INJURIES | attempt 1
API requests: 1
API-FOOTBALL PRE-MATCH ODDS | attempt 1
Created: 2
Empty: 1
Available: 1
API requests: 5
Daily remaining: 7488
HISTORICAL BACKFILL | attempt 1
API requests this run: 99/7000
API requests this run: 100
Daily remaining: 7388
Stop reason: max_requests
NORMALIZATION | attempt 1
Created: 999
PIPELINE FINISH: 2026-09-03T04:20:07+03:00
STATUS: 1
PIPELINE START: unfinished
'''
        runs = parse_runs(text, 'fixture')
        self.assertEqual(len(runs), 1)
        run = runs[0]
        self.assertEqual(run['status'], 1)
        self.assertEqual(run['stages']['odds'][0]['created'], 2)
        self.assertEqual(run['stages']['historical'][0]['api_requests'], 100)
        budget = daily_budget(run)
        self.assertIsNone(budget['requests_before_historical'])
        self.assertEqual(budget['known_requests_before_historical'], 12)
        self.assertEqual(budget['prospective_odds_requests'], 5)
        self.assertEqual(budget['historical_header_depletion'], 100)
        self.assertEqual(run['stages']['recent'][0]['evidence'], [])

    def test_header_increase_preserved(self):
        text = 'PIPELINE START: day\n'
        for name in ('RECENT SYNC', 'API-FOOTBALL PREDICTIONS', 'API-FOOTBALL INJURIES', 'API-FOOTBALL PRE-MATCH ODDS', 'HISTORICAL BACKFILL'):
            text += f'{name} | attempt 1\nAPI requests: 3\nDaily remaining: {100 if name != "HISTORICAL BACKFILL" else 120}\n'
        text += 'PIPELINE FINISH: end\n'
        budget = daily_budget(parse_runs(text, 'fixture')[0])
        self.assertEqual(budget['requests_before_historical'], 12)
        self.assertEqual(budget['historical_header_depletion'], -20)


if __name__ == '__main__':
    unittest.main()
