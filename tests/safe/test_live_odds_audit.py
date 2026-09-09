"""Synthetic BV-002A tests: no production settings, DB, network or match outcomes."""
import copy
from datetime import datetime, timedelta, timezone
import inspect
import json
import unittest
from unittest.mock import MagicMock, patch

from predictions.services import live_odds_audit as a
from scripts import run_bv002a as runner


def snapshot(bet_id='1', values=None, sid=1, bid=12):
    name, _, selections = a.MAPPING[bet_id]
    values = values if values is not None else [{'value': v, 'odd': '2.2'} for v in selections]
    kickoff = datetime(2026, 9, 10, tzinfo=timezone.utc)
    return dict(id=sid, match_id=101, fixture_id='201', snapshot_label='T24', kickoff=kickoff,
        captured_at=kickoff-timedelta(hours=7), hours_to_kickoff=7, available=True,
        source_updated_at=None, bookmaker_count=1, bet_count=1,
        raw_data={'paging': {'current': 1, 'total': 1}, 'response': [{'fixture': {'id': 201},
            'league': {'id': 39}, 'update': '2026-09-09T16:00:00Z',
            'bookmakers': [{'id': bid, 'name': 'Synthetic Book', 'bets': [
                {'id': int(bet_id), 'name': name, 'values': values}]}]}]})


def bet(row):
    return row['raw_data']['response'][0]['bookmakers'][0]['bets'][0]


def records(target='1X2'):
    market, line, selections = a.MARKETS[target]
    row = snapshot()
    return [dict(match_id='101', fixture_id='201', raw_snapshot_id='1',
        captured_at=row['captured_at'].isoformat(), kickoff=row['kickoff'].isoformat(),
        bookmaker_id='12', bookmaker_name='Synthetic Book', provider='api_football',
        market_id=market, market_version='markets.v1', line=line, selection_id=s,
        decimal_odds='2.2') for s in selections]


class AuditTests(unittest.TestCase):
    def setUp(self):
        self.stack = []
        for target in ('socket.socket.connect', 'socket.create_connection', 'socket.getaddrinfo',
                       'psycopg.connect', 'dotenv.load_dotenv'):
            p = patch(target, side_effect=AssertionError('DB/network/secrets forbidden'))
            p.start()
            self.addCleanup(p.stop)

    def test_bookmaker_extraction_and_exact_inventory(self):
        result = a.audit([snapshot()])
        self.assertEqual(result['bookmakers']['unique_ids'], 1)
        self.assertEqual(result['bookmakers']['by_snapshots'][0]['bookmaker_id'], '12')
        self.assertEqual(result['markets'][0], dict(provider_bet_id='1', provider_bet_name='Match Winner',
            snapshots_count=1, matches_count=1, bookmakers_count=1))

    def test_exact_market_and_selection_mapping(self):
        for bid, (name, target, values) in a.MAPPING.items():
            for value, selection in values.items():
                self.assertEqual(a.map_selection(bid, name, value), (target, selection, a.MARKETS[target][1]))
        for args in [('99', 'Match Winner', 'Home'), ('1', 'Match winner', 'Home'),
                     ('1', 'Match Winner', 'home'), ('8', 'Both Teams Score', 'Maybe'),
                     ('5', 'Goals Over/Under', 'Over 3.5'), ('5', 'Goals Over/Under', 'Over 2.5', '3.5')]:
            with self.subTest(args=args), self.assertRaises(ValueError):
                a.map_selection(*args)

    def test_each_target_complete_and_missing(self):
        for bid, (_, target, _) in a.MAPPING.items():
            row = snapshot(bid)
            self.assertEqual(a.audit([row])['targets'][target]['sets']['complete_sets'], 1)
            bet(row)['values'].pop()
            result = a.audit([row])['targets'][target]
            self.assertEqual(result['sets']['complete_sets'], 0)
            self.assertEqual(result['sets']['missing_selection'], 1)

    def test_duplicate_selection_even_equal_price_rejected(self):
        row = snapshot()
        bet(row)['values'].append(copy.deepcopy(bet(row)['values'][0]))
        self.assertEqual(a.audit([row])['targets']['1X2']['sets']['duplicate_selection'], 1)

    def test_no_mixed_bookmakers_or_snapshots(self):
        for field in ('bookmaker_id', 'raw_snapshot_id', 'captured_at', 'fixture_id'):
            rows = records()
            rows[1][field] = '2026-09-09T16:59:00Z' if field == 'captured_at' else '999'
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, 'mixed_observations'):
                a.complete_set(rows)
        row = snapshot()
        book = row['raw_data']['response'][0]['bookmakers'][0]
        other = copy.deepcopy(book)
        other['id'] = 13
        other['bets'][0]['values'] = [book['bets'][0]['values'].pop()]
        row['raw_data']['response'][0]['bookmakers'].append(other)
        self.assertEqual(a.audit([row])['targets']['1X2']['sets']['complete_sets'], 0)
        row2 = snapshot(sid=2)
        bet(row2)['values'] = bet(row)['values'][-1:]
        self.assertEqual(a.audit([row, row2])['targets']['1X2']['sets']['complete_sets'], 0)

    def test_invalid_decimal_odds_reason_counts(self):
        for value in (None, 'NaN', 'Infinity', float('nan'), float('inf'), 0, -2, 1, '1.0',
                      '2,4', 'abc', True, ' 2.2', '2_0', '1e3', [], '9'*400):
            with self.subTest(value=repr(value)), self.assertRaises(ValueError):
                a.price(value)
            row = snapshot()
            bet(row)['values'][0]['odd'] = value
            result = a.audit([row])
            self.assertEqual(result['targets']['1X2']['sets']['complete_sets'], 0)
            self.assertTrue(result['reason_counts'])

    def test_no_vig_and_overround(self):
        normalized, overround = a.complete_set(records())
        self.assertAlmostEqual(sum(r['no_vig_probability'] for r in normalized), 1)
        self.assertAlmostEqual(overround, 3/2.2-1)
        self.assertAlmostEqual(normalized[0]['raw_implied_probability'], 1/2.2)
        negative = snapshot('8', [{'value': v, 'odd': '3'} for v in ('Yes', 'No')])
        self.assertEqual(a.audit([negative])['targets']['BTTS']['sets']['nonpositive_overround_sets'], 1)

    def test_point_in_time_hard_rule(self):
        for delta in (0, -1):
            row = snapshot()
            row['captured_at'] = row['kickoff'] - timedelta(seconds=delta)
            with self.assertRaisesRegex(ValueError, 'not_pre_kickoff'):
                a.point_in_time(row)
            self.assertEqual(a.audit([row])['targets']['1X2']['sets']['complete_sets'], 0)

    def test_hours_consistency_and_t24_label(self):
        row = snapshot()
        self.assertEqual(a.point_in_time(row), (7*3600, True))
        row['hours_to_kickoff'] = 24
        report = a.audit([row])
        self.assertEqual(report['reason_counts']['hours_to_kickoff_mismatch'], 1)
        self.assertEqual(report['point_in_time']['buckets']['6–12h'], 1)
        self.assertEqual(report['point_in_time']['hours_quantiles']['median'], 7)
        self.assertFalse(report['point_in_time']['label_is_exact_horizon'])

    def test_bucket_boundaries_and_quantiles(self):
        rows = []
        for i, h in enumerate([6, 12, 18, 24, 30], 1):
            row = snapshot(sid=i)
            row['captured_at'] = row['kickoff'] - timedelta(hours=h)
            row['hours_to_kickoff'] = h
            rows.append(row)
        self.assertEqual(list(a.audit(rows)['point_in_time']['buckets'].values()), [1]*5)
        self.assertEqual(a.quantiles([1, 2, 3]), {'p10': 1.2, 'median': 2., 'p90': 2.8})

    def test_identity_deterministic_and_provenance_specific(self):
        first, _ = a.complete_set(records())
        second, _ = a.complete_set(list(reversed(records())))
        self.assertEqual({r['observation_id'] for r in first}, {r['observation_id'] for r in second})
        rows = records()
        for r in rows:
            r['raw_snapshot_id'] = '2'
        third, _ = a.complete_set(rows)
        self.assertFalse({r['observation_id'] for r in first} & {r['observation_id'] for r in third})

    def test_unknown_selection_and_market_fail_closed(self):
        row = snapshot()
        bet(row)['values'].append({'value': 'Extra', 'odd': '2.2'})
        self.assertEqual(a.audit([row])['targets']['1X2']['sets']['complete_sets'], 0)
        bet(row)['id'] = 99
        result = a.audit([row])
        self.assertEqual(result['reason_counts']['unknown_market_blocks'], 1)
        self.assertEqual(result['targets']['1X2']['sets']['complete_sets'], 0)
        rows = records()
        rows[0]['selection_id'] = 'OTHER'
        with self.assertRaisesRegex(ValueError, 'unknown_selection'):
            a.complete_set(rows)

    def test_other_lines_never_fill_two_point_five(self):
        row = snapshot('5')
        bet(row)['values'].extend([{'value': 'Over 3.5', 'odd': '3'}, {'value': 'Under 3.5', 'odd': '1.4'}])
        self.assertEqual(a.audit([row])['targets']['OVER_2_5']['sets']['complete_sets'], 1)
        bet(row)['values'].pop(1)
        self.assertEqual(a.audit([row])['targets']['OVER_2_5']['sets']['complete_sets'], 0)

    def test_source_update_conflict_and_explicit_line_conflict(self):
        rows = records()
        rows[0]['provenance'] = {'response_source_updated_at': '2026-09-09T12:00:00Z'}
        with self.assertRaisesRegex(ValueError, 'mixed_source_updates'):
            a.complete_set(rows)
        malformed = snapshot()
        malformed['raw_data']['response'][0]['update'] = []
        self.assertEqual(a.audit([malformed])['targets']['1X2']['sets']['complete_sets'], 0)
        malformed['fixture_id'] = None
        self.assertEqual(a.audit([malformed])['targets']['1X2']['sets']['complete_sets'], 0)
        row = snapshot('5')
        bet(row)['values'].append({'value': 'Over 3.5', 'line': '2.5', 'odd': '2'})
        self.assertEqual(a.audit([row])['targets']['OVER_2_5']['sets']['complete_sets'], 0)
        row = snapshot('5')
        bet(row)['values'][0]['value'] = 'Over 2.50'
        self.assertEqual(a.audit([row])['targets']['OVER_2_5']['sets']['complete_sets'], 0)

    def test_empty_population_and_invalid_time_still_described(self):
        report = a.audit([])
        self.assertIsNone(report['targets']['1X2']['coverage_over_all_snapshots'])
        self.assertIsNone(report['point_in_time']['hours_quantiles']['median'])
        row = snapshot()
        row['captured_at'] = row['kickoff'] + timedelta(hours=1)
        report = a.audit([row])
        self.assertEqual(report['point_in_time']['hours_quantiles']['median'], -1)
        self.assertEqual(report['point_in_time']['buckets']['other'], 1)
        self.assertEqual(report['reason_counts']['invalid_point_in_time'], 1)
        with self.assertRaisesRegex(ValueError, 'duplicate_snapshot_row'):
            a.audit([snapshot(), snapshot()])

    def test_aliases_reported_never_merged(self):
        x, y, z = snapshot(), snapshot(sid=2), snapshot(sid=3, bid=13)
        y['raw_data']['response'][0]['bookmakers'][0]['name'] = 'Alias'
        result = a.audit([x, y, z])['bookmakers']
        self.assertEqual(result['unique_ids'], 2)
        self.assertEqual(len(result['aliases']), 1)
        self.assertEqual(len(result['shared_names']), 1)

    def test_paginated_payload_and_duplicate_pages(self):
        row = snapshot()
        page1, page2 = row['raw_data'], copy.deepcopy(row['raw_data'])
        page1['paging'] = {'current': 1, 'total': 2}
        page2['paging'] = {'current': 2, 'total': 2}
        page2['response'][0]['bookmakers'][0]['id'] = 13
        row['raw_data'] = {'pages': [page1, page2], 'pagination': {'current': 2, 'total': 2, 'pages_captured': 2}}
        self.assertEqual(a.audit([row])['targets']['1X2']['sets']['complete_sets'], 2)
        page2['response'][0]['bookmakers'][0]['id'] = 12
        self.assertEqual(a.audit([row])['targets']['1X2']['sets']['complete_sets'], 0)
        page2['paging']['current'] = 1
        self.assertEqual(a.audit([row])['availability']['malformed_payload'], 1)

    def test_fixture_identity_and_malformed_sibling_fail_closed(self):
        for kind in ('fixture', 'sibling'):
            row = snapshot()
            item = row['raw_data']['response'][0]
            if kind == 'fixture':
                item['fixture']['id'] = 999
            else:
                item['bookmakers'].append('bad')
            self.assertEqual(a.audit([row])['targets']['1X2']['sets']['complete_sets'], 0)

    def test_availability_structural_causes(self):
        x = snapshot()
        x['available'] = False
        x['raw_data']['response'] = []
        y = snapshot(sid=2)
        y['raw_data']['response'][0]['bookmakers'] = []
        z = snapshot(sid=3)
        z['raw_data']['response'][0]['bookmakers'][0]['bets'] = []
        report = a.audit([x, y, z])
        for key in ('empty_response', 'no_bookmakers', 'no_bets', 'available_false'):
            self.assertEqual(report['availability'][key], 1)
        self.assertEqual(report['availability']['available_true'], 2)

    def test_coverage_uses_distinct_snapshots_matches_bookmakers(self):
        rows = [snapshot(), snapshot(sid=2), snapshot(sid=3)]
        rows[2]['available'] = False
        rows[2]['raw_data']['response'] = []
        result = a.audit(rows)['targets']['1X2']
        self.assertEqual(result['complete']['snapshots_count'], 2)
        self.assertEqual(result['complete']['matches_count'], 1)
        self.assertAlmostEqual(result['coverage_over_all_snapshots'], 2/3)
        self.assertEqual(result['coverage_over_available_snapshots'], 1)

    def test_2025_guard_before_payload_access(self):
        class Guard(dict):
            def __getitem__(self, key):
                if key != 'kickoff':
                    raise AssertionError('Non-scope access forbidden')
                return super().__getitem__(key)
        with self.assertRaisesRegex(ValueError, 'outside_scope'):
            a.audit([Guard(kickoff=datetime(2025, 1, 1, tzinfo=timezone.utc))])

    def test_no_outcomes_no_network_no_strategy_and_deterministic_output(self):
        class Guard(dict):
            def get(self, key, default=None):
                if key in ('score', 'goals', 'teams', 'status', 'result'):
                    raise AssertionError('Outcome access forbidden')
                return super().get(key, default)
            def items(self):
                raise AssertionError('No arbitrary payload traversal')
        row = snapshot()
        row['raw_data']['response'][0] = Guard(row['raw_data']['response'][0])
        one = json.dumps(a.audit([row]), sort_keys=True, allow_nan=False)
        self.assertEqual(one, json.dumps(a.audit([row]), sort_keys=True, allow_nan=False))
        self.assertEqual(list(inspect.signature(a.audit).parameters), ['rows'])
        self.assertFalse({'roi', 'expected_value', 'select_bets', 'profit'} & set(vars(a)))

    def connection(self, readonly='on', isolation='repeatable read'):
        connection = MagicMock(autocommit=False)
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.side_effect = [(readonly,), (isolation,)]
        row = snapshot()
        cursor.fetchmany.side_effect = [[tuple(row[k] for k in runner.COLUMNS)], []]
        return connection, cursor

    def test_no_db_writes_fixed_query_readonly_repeatable_rollback(self):
        connection, cursor = self.connection()
        result = runner.read_only_audit(connection)
        statements = [call.args[0] for call in cursor.execute.call_args_list]
        self.assertEqual(statements[0], 'SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        self.assertEqual(statements[-1], runner.SQL)
        self.assertEqual(cursor.execute.call_args.args[1], (a.START,))
        self.assertFalse(any(word in runner.SQL.lower() for word in ('score', 'goal', 'join', 'football_match')))
        self.assertEqual(result['inventory']['snapshots'], 1)
        connection.rollback.assert_called_once()
        connection.commit.assert_not_called()
        self.assertTrue(all(s.startswith(('SET ', 'SHOW ', 'SELECT ')) for s in statements))

    def test_unsafe_transaction_and_fetch_failure_rollback(self):
        for readonly, isolation in [('off', 'repeatable read'), ('on', 'read committed')]:
            conn, cursor = self.connection(readonly, isolation)
            with self.assertRaises(ValueError):
                runner.read_only_audit(conn)
            self.assertNotIn(runner.SQL, [c.args[0] for c in cursor.execute.call_args_list])
            conn.rollback.assert_called_once()
        conn, cursor = self.connection()
        cursor.fetchmany.side_effect = RuntimeError('synthetic failure')
        with self.assertRaises(RuntimeError):
            runner.read_only_audit(conn)
        conn.rollback.assert_called_once()

    def test_operator_output_and_secret_redaction(self):
        conn, _ = self.connection()
        with patch('sys.argv', ['run_bv002a', '--operator-live']), patch('psycopg.connect', return_value=conn), patch('builtins.print') as output:
            runner.main()
        self.assertEqual(json.loads(output.call_args.args[0])['inventory']['snapshots'], 1)
        conn.close.assert_called_once()
        with patch('sys.argv', ['run_bv002a', '--operator-live']), patch('psycopg.connect', side_effect=RuntimeError('FAKE_SECRET')):
            with self.assertRaises(SystemExit) as exc:
                runner.main()
            self.assertNotIn('FAKE_SECRET', str(exc.exception))


if __name__ == '__main__':
    unittest.main()
