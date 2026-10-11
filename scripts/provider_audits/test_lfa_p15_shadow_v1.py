"""Dependency-free regression tests for LFA shadow adapter's offline helpers."""
import json
import tempfile
import unittest
from datetime import timezone
from pathlib import Path

import lfa_p15_shadow_v1 as s


class ShadowTests(unittest.TestCase):
    def test_lfa_naive_only(self):
        d = s.lfa_date_utc_hypothesis('2026-10-11 00:30:00')
        self.assertEqual(d.isoformat(), '2026-10-11T00:30:00+00:00')
        self.assertEqual(d.tzinfo, timezone.utc)
        self.assertIsNone(s.lfa_date_utc_hypothesis('2026-10-11 00:30:00+03:00'))

    def test_explicit_timezone_required(self):
        self.assertIsNone(s.parse_utc('2026-10-10 12:00:00'))
        self.assertEqual(s.parse_utc('2026-10-10T12:00:00Z').hour, 12)

    def test_zero_is_valid(self):
        self.assertEqual(s.number('0'), 0)
        self.assertEqual(s.number('0%'), 0)
        self.assertIsNone(s.number('-'))
        self.assertIsNone(s.number(True))

    def test_paired_lfa_fields(self):
        x = {'stats': [
            {'type': 'shots', 'home': '12', 'away': 8},
            {'type': 'shots_on_target', 'home': 7, 'away': 1},
            {'type': 'corners', 'home': 5, 'away': 3},
            {'type': 'possession', 'home': '54%', 'away': '46%'},
            {'type': 'expected_goals', 'home': '1.8', 'away': '0.6'},
        ]}
        p = s.lfa_pairs(x)
        self.assertTrue(s.stats_flags(p)['core_four'])
        self.assertTrue(s.stats_flags(p)['xg'])
        self.assertEqual(p['possession'], [54.0, 46.0])

    def test_api_raw_requires_two_distinct_teams(self):
        def block(tid):
            return {'team': {'id': tid}, 'statistics': [
                {'type': 'Total Shots', 'value': 10},
                {'type': 'Shots on Goal', 'value': '5'},
                {'type': 'Corner Kicks', 'value': 0},
                {'type': 'Ball Possession', 'value': '60%'},
                {'type': 'expected_goals', 'value': '1.22'},
            ]}
        self.assertTrue(s.stats_flags(s.api_raw_pairs({'response': [block(1),block(2)]}))['core_four'])
        self.assertEqual(s.api_raw_pairs({'response': [block(1),block(1)]}), {})
        self.assertEqual(s.api_raw_pairs({'response': [block(1)]}), {})

    def test_manifest_checksum_detects_tamper(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'manifest.json'
            obj = {'selected_count': 1, 'targets': [{'external_id': 'abcd12345'}]}
            obj['cohort_sha256'] = s.digest(obj['targets'])
            s.atomic_json(path, obj)
            self.assertEqual(s.read_manifest(path)['selected_count'], 1)
            self.assertRaises(FileExistsError, s.atomic_json, path, obj)
            modified = s.jload(path)
            modified['targets'].append({'external_id': 'oops'})
            path.write_text(json.dumps(modified))
            with self.assertRaises(SystemExit):
                s.read_manifest(path)

    def test_assess_alignment_only_review(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shadow = root / 'p15_shadow_v1'
            (shadow / 'details').mkdir(parents=True)
            row = {'external_id':'sample0001','canonical_id':1,
                   'canonical_utc':'2026-10-11T00:30:00+00:00',
                   'api_raw':{'core_four':False,'xg':False,'core_count':0},
                   'api_normalized':{'core_four':False,'xg':False}}
            manifest = {'cohort_sha256':s.digest([row]),'targets':[row]}
            obj = {'response':{'data':{'match_id':'sample0001',
                      'match_date':'2026-10-11 00:30:00', 'stale':False,
                      'stats':[{'type':key,'home':1,'away':0} for key in s.STATS],
                      'events':[]}}}
            s.atomic_json(shadow/'details'/'sample0001.json', obj)
            s.assess(root, shadow, manifest)
            report = s.jload(next((shadow/'reports').glob('*.json')))
            self.assertEqual(report['counts']['potential_raw_core_gain'], 1)
            self.assertEqual(report['counts']['potential_raw_xg_gain'], 1)
            self.assertEqual(report['rows'][0]['identity_gate'], 'TIME_ALIGNED_RESEARCH_ONLY')
            self.assertTrue('NO_SAFE' in report['policy'])

    def test_assess_rejects_wrong_match_and_date(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shadow = root/'p15_shadow_v1'
            (shadow/'details').mkdir(parents=True)
            row = {'external_id':'sample0001','canonical_id':1,
                   'canonical_utc':'2026-10-11T00:30:00+00:00',
                   'api_raw':{'core_four':False,'xg':False,'core_count':0}}
            manifest={'cohort_sha256':s.digest([row]),'targets':[row]}
            obj={'response':{'data':{'match_id':'wrong',
                 'match_date':'2026-10-11 00:30:00', 'stats':[]}}}
            s.atomic_json(shadow/'details'/'sample0001.json',obj)
            s.assess(root,shadow,manifest)
            report=s.jload(next((shadow/'reports').glob('*.json')))
            self.assertEqual(report['rows'][0]['identity_gate'],'ID_MISMATCH')
            self.assertEqual(report['counts'].get('potential_raw_core_gain',0),0)


if __name__ == '__main__':
    unittest.main()
