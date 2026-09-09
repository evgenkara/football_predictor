"""Synthetic BV-001 contracts; stdlib unittest, no Django or live services."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
import socket
import subprocess
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from predictions.services import bookmaker_value_readiness as b
from scripts import run_bv001 as audit


KICKOFF = datetime(2024, 6, 1, 12, tzinfo=timezone.utc)


def quotes(target='BTTS', hours=6, **overrides):
    return tuple(replace(b.Quote(1, KICKOFF, 'oddspapi', 'fixture-1', 'pinnacle', 'Pinnacle',
        target, selection, b.MARKETS[target][1], KICKOFF - timedelta(hours=hours), '2.1',
        f'raw:{hours}'), **overrides) for selection in b.MARKETS[target][2])


class ContractTests(unittest.TestCase):
    def test_decimal_implied_probability(self):
        self.assertEqual(b.implied_probability('2.5'), Decimal('0.4'))

    def test_proportional_no_vig(self):
        rows = (replace(quotes()[0], decimal_odds='1.8'), quotes()[1])
        result = b.complete_set(rows)
        self.assertLess(abs(sum(result['no_vig_probability'].values()) - 1), Decimal('1e-25'))
        self.assertEqual(result['overround'], sum(result['raw_implied_probability'].values()) - 1)
        self.assertEqual(result['method'], 'proportional_no_vig_v1')

    def test_each_complete_set_required(self):
        for target in ('1X2', 'BTTS', 'OVER_2_5'):
            with self.subTest(target=target):
                self.assertTrue(b.complete_set(quotes(target)))
                with self.assertRaisesRegex(ValueError, 'Complete'):
                    b.complete_set(quotes(target)[:-1])

    def test_invalid_odds(self):
        for price in (None, 0, -2, 1, .9, True, 'NaN', 'Infinity', '-Infinity', 'broken', ''):
            with self.subTest(price=price), self.assertRaises(ValueError):
                b.complete_set((replace(quotes()[0], decimal_odds=price), quotes()[1]))

    def test_duplicate_selection(self):
        with self.assertRaisesRegex(ValueError, 'Duplicate'):
            b.complete_set((*quotes(), quotes()[0]))

    def test_mixed_timestamps(self):
        with self.assertRaisesRegex(ValueError, 'Mixed timestamps'):
            b.complete_set((quotes(hours=6)[0], quotes(hours=7)[1]))

    def test_mixed_snapshot_identity(self):
        for field, value in (('match_id', 2), ('provider', 'api_football'),
                             ('bookmaker_id', 'other'), ('raw_ref', 'other'),
                             ('provider_fixture_id', 'other'), ('bookmaker_name', 'Other')):
            with self.subTest(field=field), self.assertRaises(ValueError):
                b.complete_set((replace(quotes()[0], **{field: value}), quotes()[1]))

    def test_post_and_at_kickoff_rejected(self):
        for hours in (0, -1):
            with self.subTest(hours=hours), self.assertRaisesRegex(ValueError, 'kickoff'):
                b.complete_set(quotes(hours=hours))

    def test_naive_time_and_bad_lines(self):
        for field, value in (('kickoff', KICKOFF.replace(tzinfo=None)),
                             ('fetched_at', KICKOFF.replace(tzinfo=None)),
                             ('line', '2.50'), ('line', float('nan'))):
            with self.subTest(field=field), self.assertRaises(ValueError):
                b.complete_set(quotes('OVER_2_5', **{field: value}))

    def test_fixed_horizons_inclusive_cutoff(self):
        series = [quotes(hours=h) for h in (25, 24, 7, 6, 2, 1, .5, -1)]
        for h in (24, 6, 1):
            self.assertEqual(b.latest_before_horizon(series, KICKOFF, h), quotes(hours=h))

    def test_latest_before_cutoff_not_best_price(self):
        old = quotes(hours=8, decimal_odds='9.0')
        recent = quotes(hours=7, decimal_odds='1.8')
        self.assertEqual(b.latest_before_horizon([recent, old], KICKOFF, 6), recent)

    def test_no_future_snapshot_leakage(self):
        self.assertIsNone(b.latest_before_horizon([quotes(hours=5), quotes(hours=-1)], KICKOFF, 6))
        self.assertEqual(b.latest_before_horizon([quotes(hours=7), quotes(hours=5)], KICKOFF, 6), quotes(hours=7))

    def test_no_stale_fallback_after_invalid_latest(self):
        for latest in (quotes(hours=7, available=False), quotes(hours=7)[:1]):
            with self.assertRaises(ValueError):
                b.latest_before_horizon([quotes(hours=8), latest], KICKOFF, 6)

    def test_ambiguous_equal_time_and_cross_bookmaker_rejected(self):
        for second in (quotes(), quotes(bookmaker_id='other')):
            with self.assertRaises(ValueError):
                b.latest_before_horizon([quotes(), second], KICKOFF, 6)

    def test_invalid_horizon(self):
        for hours in (0, -1, float('nan'), float('inf'), True):
            with self.assertRaises(ValueError):
                b.latest_before_horizon([quotes()], KICKOFF, hours)

    def test_exact_market_mapping(self):
        for mid, (target, selections) in b.ODDSPAPI.items():
            for sid, selection in selections.items():
                self.assertEqual(b.map_selection('oddspapi', mid, sid, b.MARKETS[target][1]), (target, selection))
        for args in (('api_football', '101', '101', None),
                     ('oddspapi', 'Full Time Result', 'Home', None),
                     ('oddspapi', '1010', '1011', '1.5'),
                     ('oddspapi', '101', '104', None)):
            with self.assertRaises(ValueError):
                b.map_selection(*args)

    def test_bookmaker_identity_no_alias_merge(self):
        self.assertNotEqual(b.bookmaker_key('oddspapi', 'pinnacle'), b.bookmaker_key('api_football', 'pinnacle'))
        self.assertNotEqual(b.bookmaker_key('oddspapi', 'Pinnacle'), b.bookmaker_key('oddspapi', 'pinnacle'))
        with self.assertRaises(ValueError):
            b.bookmaker_key('oddspapi', ' pinnacle ')

    def test_model_selection_alignment(self):
        for target, selection, probabilities, expected in (
            ('1X2', 'AWAY', {'H': .2, 'D': .3, 'A': .5}, .5),
            ('BTTS', 'YES', {'btts_yes': .7, 'btts_no': .3}, .7),
            ('BTTS', 'NO', {'btts_yes': .7, 'btts_no': .3}, .3),
            ('OVER_2_5', 'OVER', {'over_2_5': .6, 'under_2_5': .4}, .6),
            ('OVER_2_5', 'UNDER', {'over_2_5': .6, 'under_2_5': .4}, .4)):
            self.assertEqual(b.aligned_probability(target, selection, probabilities, KICKOFF), expected)
        with self.assertRaises(ValueError):
            b.aligned_probability('BTTS', 'YES', {'over_2_5': .6, 'under_2_5': .4}, KICKOFF)

    def test_2025_guard_before_payload_access(self):
        class ForbiddenPayload(dict):
            def __iter__(self):
                raise AssertionError('2025 payload accessed')
        with self.assertRaisesRegex(ValueError, '2025 forbidden'):
            b.aligned_probability('BTTS', 'YES', ForbiddenPayload(), b.END)
        with self.assertRaisesRegex(ValueError, '2025 forbidden'):
            b.complete_set(quotes(kickoff=b.END, decimal_odds=object()))


class AuditTests(unittest.TestCase):
    def connection(self, readonly='on', isolation='repeatable read'):
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.side_effect = [(readonly,), (isolation,)]
        cursor.fetchmany.side_effect = [[('public', 'example_odds', 'fetched_at', 'timestamp with time zone', 'NO')], []]
        return connection, cursor

    def test_db_read_only_adapter_and_rollback(self):
        connection, cursor = self.connection()
        result = audit.discover_schema(connection)
        statements = [call.args[0] for call in cursor.execute.call_args_list]
        self.assertEqual(statements[0], 'SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        self.assertIn('information_schema.columns', statements[-1])
        self.assertEqual(result['football_rows_scanned'], 0)
        self.assertEqual(result['catalog_rows_returned'], 1)
        connection.rollback.assert_called_once()
        connection.commit.assert_not_called()

    def test_rollback_on_failure_and_no_query_when_unsafe(self):
        for readonly, isolation in (('off', 'repeatable read'), ('on', 'read committed')):
            conn, cursor = self.connection(readonly, isolation)
            with self.assertRaises(RuntimeError):
                audit.discover_schema(conn)
            self.assertNotIn(audit.SCHEMA_SQL, [call.args[0] for call in cursor.execute.call_args_list])
            conn.rollback.assert_called_once()
        conn, cursor = self.connection()
        cursor.fetchmany.side_effect = RuntimeError('failure')
        with self.assertRaises(RuntimeError):
            audit.discover_schema(conn)
        conn.rollback.assert_called_once()

    def test_operator_entrypoint_no_settings_and_no_commit(self):
        connection, _ = self.connection()
        with tempfile.TemporaryDirectory() as directory:
            with (patch('sys.argv', ['run_bv001', '--schema-only', '--output', directory + '/schema.json']),
                  patch('psycopg.connect', return_value=connection) as connect,
                  patch('dotenv.load_dotenv', side_effect=AssertionError('dotenv forbidden')),
                  patch.object(socket.socket, 'connect', side_effect=AssertionError('network forbidden'))):
                audit.main()
            self.assertEqual(connect.call_args.kwargs['service'], 'magicscore_bv001_readonly')
            self.assertIn('default_transaction_read_only=on', connect.call_args.kwargs['options'])
            connection.rollback.assert_called_once()
            connection.close.assert_called_once()
            connection.commit.assert_not_called()

    def historical_source_audit(self):
        # BV-001 is frozen before production odds source reconciliation.
        # Exercise its original contract on actual milestone source in /tmp.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for relative in audit.EVIDENCE:
                path = root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(subprocess.check_output(
                    ['git', 'show', f'9ec2789:{relative}'], cwd=audit.ROOT))
            return audit.source_audit(root=root)

    def test_current_source_requires_new_audit_after_reconciliation(self):
        with self.assertRaisesRegex(ValueError, 'Snapshot model now present'):
            audit.source_audit()

    def test_no_network_and_deterministic_json(self):
        with (patch.object(socket.socket, 'connect', side_effect=AssertionError('Network forbidden')),
              patch.object(socket, 'create_connection', side_effect=AssertionError('Network forbidden'))):
            first = self.historical_source_audit()
            self.assertEqual(audit.json_text(first), audit.json_text(self.historical_source_audit()))
            self.assertTrue(all(v is None for v in first['inventory'].values()))
            self.assertEqual(first['status'], 'BLOCKED_MISSING_API_FOOTBALL_ODDS_SOURCE_AND_DATA')
            with self.assertRaises(ValueError):
                audit.json_text({'bad': float('nan')})

    def test_no_profitability_or_ev_based_selection_surface(self):
        # Audit API accepts neither outcomes nor model probabilities for selection.
        import inspect
        self.assertEqual(list(inspect.signature(b.latest_before_horizon).parameters), ['snapshots', 'kickoff', 'hours'])
        functions = [name for name, value in vars(b).items() if inspect.isfunction(value)]
        self.assertFalse(any(name in functions for name in ('roi', 'profit', 'expected_value', 'select_bets')))
        safety = self.historical_source_audit()['safety']
        for key in ('historical_roi', 'historical_ev', 'ev_based_selection', 'profit', 'yield', 'drawdown', 'clv_calculated'):
            self.assertIs(safety[key], False)

    def test_frozen_v1_and_ml007c_untouched(self):
        for path in (audit.ARTIFACT, 'artifacts/ml/protocols/magicscore_1x2_hgb_compact_v1.freeze.json',
                     'predictions/services/multi_market_walk_forward.py',
                     'predictions/services/multi_market_baselines.py',
                     'predictions/services/frozen_1x2_protocol.py',
                     'predictions/services/feature_registry.py'):
            original = subprocess.check_output(['git', 'show', f'3ed20f6:{path}'], cwd=audit.ROOT)
            self.assertEqual(original, (audit.ROOT / path).read_bytes(), path)


if __name__ == '__main__':
    unittest.main()
