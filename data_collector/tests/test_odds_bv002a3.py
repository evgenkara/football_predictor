from datetime import timedelta
from django.test import SimpleTestCase
from django.utils import timezone
from data_collector.management.commands.audit_odds_bv002a3 import classify, cohort_metrics, delta_bucket, horizon


class EvidenceTests(SimpleTestCase):
    def test_delta_boundaries_and_schedule_evidence(self):
        self.assertEqual([delta_bucket(s) for s in [300, 301, 3600, 3601, 21600, 21601, 86400, 86401]],
                         ['<=5m', '5-60m', '5-60m', '1-6h', '1-6h', '6-24h', '6-24h', '>24h'])
        self.assertEqual([horizon(h) for h in [6, 12, 18, 24, 30, 31]], ['6-12', '12-18', '18-24', '24-30', '24-30', 'outside'])
        old = timezone.now()
        new = old + timedelta(hours=1)
        args = (old, new, old-timedelta(hours=12), [old], {'date': new.isoformat()}, old)
        self.assertEqual(classify(['canonical_kickoff'], *args)[0], 'A')
        self.assertEqual(classify(['canonical_mapping'], *args)[0], 'B')
        self.assertEqual(classify(['canonical_kickoff'], old, new, old, [], {}, None)[0], 'C')

    def test_cohort_deduplicates_retries_and_excludes_legacy_failures(self):
        base = dict(match_id=1, season_id=9, hours_to_kickoff=24, initial_state='absent', requests=1,
                    outcome='created', available=False)
        legacy = dict(base, match_id=2, initial_state='unavailable', outcome='still_empty')
        never = dict(base, match_id=3, requests=0, outcome='not_attempted')
        promoted = dict(base, initial_state='unavailable', outcome='promoted', available=True, bookmaker_count=2, bet_count=3)
        runs = [dict(started_at='1', candidate_evidence=[base, legacy, never]),
                dict(started_at='2', candidate_evidence=[promoted])]
        result = cohort_metrics(runs)
        self.assertEqual(result['eligible_fixtures'], 2)
        self.assertEqual(result['attempted_fixtures'], 1)
        self.assertEqual(result['available'], 1)
        self.assertEqual(result['snapshots_created'], 1)
        self.assertEqual(result['coverage_among_eligible'], .5)
        self.assertEqual(result['availability_among_attempted'], 1)
        self.assertEqual(result['by_season_horizon']['9 / 24-30']['available'], 1)
