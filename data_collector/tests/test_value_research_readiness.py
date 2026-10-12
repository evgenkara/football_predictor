from copy import deepcopy
from datetime import timedelta
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.management import call_command
from django.test import SimpleTestCase

from data_collector.tests.test_value_research_cohort import candidate
from football.research.cohort import build, classify, dt
from football.research.eras import POST_A5_AT, research_era
from football.research.readiness import audit, consensus, metrics, week_start, split_readiness, stability


def source(candidates=None, cutoff='2026-09-12T22:00:00+00:00'):
    return dict(as_of=cutoff, start='2026-09-01T00:00:00+00:00', candidates=candidates or [])


def post_candidate(decision=POST_A5_AT, mid=1):
    c = candidate()
    kickoff = (decision+timedelta(hours=12)).isoformat()
    c['match'].update(id=mid, start_timestamp=kickoff, updated_at=(decision+timedelta(hours=15)).isoformat())
    # Fixture dict is shared in this synthetic source.
    c['match']['raw_data']['api_football']['fixture']['date'] = kickoff
    c['snapshots'][0].update(kickoff=kickoff, captured_at=decision.isoformat())
    return c


class ReadinessTests(SimpleTestCase):
    def setUp(self):
        blocker = patch('requests.sessions.Session.request', side_effect=AssertionError('External HTTP forbidden'))
        self.http = blocker.start(); self.addCleanup(blocker.stop)

    def test_boundary_half_open(self):
        self.assertEqual(research_era(POST_A5_AT-timedelta(microseconds=1)), 'PRE_A5')
        self.assertEqual(research_era(POST_A5_AT), 'POST_A5')

    def test_era_uses_decision_not_kickoff(self):
        c = post_candidate(POST_A5_AT-timedelta(hours=1))
        self.assertEqual(classify(c, POST_A5_AT+timedelta(days=3))['research_era'], 'PRE_A5')

    def test_unknown_not_inferred(self):
        self.assertEqual(research_era(None), 'UNOBSERVED')
        self.assertEqual(research_era('bad'), 'INVALID_DECISION')

    def test_filter_deterministic(self):
        s = source([post_candidate()], '2026-09-16T00:00:00+00:00')
        a = build(s, era='POST_A5')
        self.assertEqual(a, build(deepcopy(s), era='POST_A5'))
        self.assertEqual(len(a[0]), 1)
        self.assertEqual(build(s, decision_before=POST_A5_AT)[0], [])
        self.assertEqual(build(s, decision_after=POST_A5_AT)[0], a[0])

    def test_invalid_filter_sequence(self):
        with self.assertRaises(ValueError):
            build(source(), decision_after=POST_A5_AT, decision_before=POST_A5_AT)

    def test_future_not_missing_failure(self):
        c = post_candidate(); c['match']['status'] = 'scheduled'
        report = audit(source([c], (POST_A5_AT+timedelta(hours=1)).isoformat()))
        self.assertEqual(report['pending_maturity'], 1)
        self.assertEqual(report['overall']['all_exclusions'], {})
        self.assertEqual(report['decision_captured'], 1)

    def test_matured_missing_outcome_excluded(self):
        c = post_candidate(); c['match']['status'] = 'scheduled'
        report = audit(source([c], '2026-09-16T00:00:00+00:00'))
        self.assertEqual(report['overall']['all_exclusions']['EXCLUDE_NO_FINAL_OUTCOME'], 1)
        self.assertEqual(report['pending_maturity'], 0)

    def test_trustworthy_label_still_waits_for_maturity(self):
        c = post_candidate()
        report = audit(source([c], '2026-09-13T00:00:00+00:00'))
        self.assertEqual(report['all_post_a5_included_before_maturation'], 1)
        self.assertEqual(report['overall']['included'], 0)

    def test_week_utc_deterministic(self):
        self.assertEqual(week_start('2026-09-14T01:00:00+03:00'), dt('2026-09-07T00:00:00Z'))
        self.assertEqual(week_start('2026-09-14T00:00:00Z'), dt('2026-09-14T00:00:00Z'))

    def test_partial_and_maturing_weeks(self):
        r = audit(source(cutoff='2026-09-22T00:00:00Z'))
        self.assertEqual([w['state'] for w in r['weeks']], ['PARTIAL_ACTIVATION','MATURING','CURRENT_PARTIAL'])
        r = audit(source(cutoff='2026-09-24T06:00:00Z'))
        self.assertEqual(r['time']['completed_weeks'], 1)

    def test_horizons_reconcile(self):
        rows, _ = build(source([post_candidate()], '2026-09-16T00:00:00Z'))
        m = metrics(rows)
        self.assertEqual(sum(m['horizons'].values()), m['included'])
        self.assertEqual(m['horizons']['12-18'], 1)

    def test_outcomes_reconcile(self):
        rows, _ = build(source([post_candidate()], '2026-09-16T00:00:00Z'))
        m = metrics(rows)
        self.assertEqual(sum(o['count'] for o in m['outcomes'].values()), m['included'])
        self.assertEqual(sum(o['rate'] for o in m['outcomes'].values()), 1)

    def test_league_concentration(self):
        row = classify(post_candidate(), dt('2026-09-16T00:00:00Z'))
        rows = [dict(row, match_id=i, tournament_id=i//2) for i in range(12)]
        m = metrics(rows)
        self.assertEqual(m['leagues']['represented'], 6)
        self.assertEqual(m['leagues']['top5_share'], 10/12)
        self.assertEqual(m['leagues']['top10_share'], 1)

    def test_bookmaker_coverage(self):
        rows, _ = build(source([post_candidate()], '2026-09-16T00:00:00Z'))
        m = metrics(rows)['bookmakers']
        self.assertEqual(m['represented'], 1)
        self.assertEqual(m['exposure_hhi'], 1)
        self.assertEqual(m['per_match']['median'], 1)
        self.assertEqual(m['at_least3_rate'], 0)

    def test_blockers_calendar_and_weeks(self):
        r = audit(source())
        self.assertIn('calendar_span_days', r['blocking_criteria'])
        self.assertIn('completed_weeks', r['blocking_criteria'])
        self.assertIn('chronological_partitions', r['blocking_criteria'])
        self.assertEqual(r['model_experiments'], 'NO-GO')

    def test_empty_weeks_do_not_make_ready(self):
        r = audit(source(cutoff='2027-01-01T00:00:00Z'))
        self.assertGreaterEqual(r['time']['completed_weeks'], 12)
        self.assertEqual(r['readiness_state'], 'ACCUMULATING')
        self.assertIsNone(r['temporal_split']['split_ids'])

    def test_invalid_split_sequence(self):
        for bounds in [('2026-09-14','2026-09-21','2026-09-21','2026-10-01'),
                       ('2026-09-14','2026-09-28','2026-09-21','2026-10-01'),
                       ('2026-09-14','2026-09-21','2026-09-28','2026-09-28')]:
            with self.assertRaises(ValueError):
                split_readiness([], *[b+'T00:00:00Z' for b in bounds])

    def test_split_support_no_overlap_and_later_test(self):
        template = classify(post_candidate(), dt('2027-01-01T00:00:00Z'))
        rows = []
        for part, day in enumerate(['2026-09-15', '2026-11-10', '2026-11-24']):
            for i in range(1800 if part==0 else 600):
                row = deepcopy(template)
                row.update(match_id=len(rows), tournament_id=i%30, decision_at=day+'T00:00:00Z')
                row['outcome'].update(label_1x2=('HOME','DRAW','AWAY')[i%3], observed_updated_at=day+'T18:00:00Z')
                row['markets'] = [dict(template['markets'][0], bookmaker_id=str(j)) for j in range(3)]
                rows.append(row)
        r = split_readiness(rows, '2026-09-14T00:00:00Z', '2026-11-09T00:00:00Z', '2026-11-23T00:00:00Z', '2026-12-07T00:00:00Z')
        self.assertTrue(r['ready'])
        sets = [set(r['split_ids'][p]) for p in ('TRAIN','VALIDATION','TEST')]
        self.assertEqual(len(set.union(*sets)), sum(map(len,sets)))
        self.assertLess(r['bounds'][1], r['bounds'][2])
        optional = split_readiness(rows, *r['bounds'], market='OU25')
        self.assertFalse(optional['ready'])
        self.assertIn('TEST:bookmakers', optional['blockers'])
        self.assertIn('TEST:outcomes', optional['blockers'])

    def test_consensus_sums_and_ignores_outcomes(self):
        row = classify(post_candidate(), dt('2026-09-16T00:00:00Z'))
        result = consensus(row['markets'])
        self.assertAlmostEqual(sum(result['probabilities'].values()), 1)
        row['outcome'] = {'label_1x2':'AWAY'}
        for m in row['markets']: m['fair'] = [0,0,1]
        self.assertEqual(result, consensus(row['markets']))
        with self.assertRaises(ValueError): consensus(row['markets']*2)

    def test_weekly_shift_flag(self):
        m = metrics([classify(post_candidate(), dt('2026-09-16T00:00:00Z'))])
        changed = deepcopy(m); changed['inclusion_rate'] = .5
        report = stability([dict(start='a',metrics=m),dict(start='b',metrics=changed)])
        self.assertIn('inclusion_rate', report[0]['review_flags'])
        self.assertFalse(report[0]['sufficient_support'])

    def test_command_no_http_or_db_on_replay(self):
        with TemporaryDirectory() as directory:
            path = Path(directory)/'source.json'; path.write_text(json.dumps(source()))
            output = Path(directory)/'report.json'; stdout = StringIO()
            call_command('audit_value_research_readiness', source=str(path), output=str(output), stdout=stdout)
            self.assertEqual(json.loads(output.read_text())['model_experiments'], 'NO-GO')
            self.assertTrue(stdout.getvalue().endswith('MODEL EXPERIMENTS: NO-GO\n'))
            self.http.assert_not_called()

    def test_future_accumulation_can_reach_go_without_policy_changes(self):
        template = classify(post_candidate(), dt('2027-01-01T00:00:00Z'))
        rows = []
        start = dt('2026-09-14T00:00:00Z')
        for week in range(12):
            for i in range(420):
                row = deepcopy(template)
                decision = start + timedelta(weeks=week, days=i%7, hours=1)
                row.update(match_id=len(rows), tournament_id=i%30, decision_at=decision.isoformat(),
                           kickoff=(decision+timedelta(hours=12)).isoformat(),
                           canonical_kickoff=(decision+timedelta(hours=12)).isoformat(),
                           horizon=('6-8','8-12','12-18')[i%3])
                row['outcome'].update(label_1x2=('HOME','DRAW','AWAY')[i%3], observed_updated_at=(decision+timedelta(hours=15)).isoformat())
                row['markets'] = [dict(template['markets'][0], bookmaker_id=str(j)) for j in range(3)]
                rows.append(row)
        full = dict(cohort_version='test', source_sha256='test', total_candidates=len(rows), included=len(rows), labels={}, complete_markets={})
        with patch('football.research.readiness.build', return_value=(rows,full)):
            r = audit(source(cutoff='2026-12-10T06:00:00Z'))
        self.assertEqual(r['model_experiments'], 'GO')
        self.assertEqual(r['readiness_state'], 'MODEL_EXPERIMENT_READY')
        self.assertTrue(r['temporal_split']['ready'])
        self.assertTrue(r['market_readiness']['1X2']['global_calibration_experiment_ready'])
        self.assertFalse(r['market_readiness']['BTTS']['global_calibration_experiment_ready'])
