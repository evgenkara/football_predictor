import unittest
from collections import Counter
import lfa_p15_shadow_v1 as s


class PrecollectTests(unittest.TestCase):
    def test_real_documented_label_schema(self):
        # Schema from /live_match_details: "label", "home", "away"
        pairs = s.lfa_pairs({'stats': [
            {'label': 'Shots', 'home': '12', 'away': '10'},
            {'label': 'Shots on Target', 'home': '5', 'away': '4'},
            {'label': 'Corners', 'home': '7', 'away': '3'},
            {'label': 'Possession', 'home': '58%', 'away': '42%'},
            {'label': 'Expected Goals', 'home': '1.4', 'away': '0.8'},
        ]})
        self.assertTrue(s.stats_flags(pairs)['core_four'])
        self.assertTrue(s.stats_flags(pairs)['xg'])

    def test_round_robin_first_twelve(self):
        sizes = [('P10_ORIGINAL',7), ('P10_GROUP',5),
                 ('P13_STRONG',6),('P13_ALIAS',5),('P13_SHIFT',1)]
        items = [dict(external_id=f'{bucket}_{i}', research_bucket=bucket)
                 for bucket, n in sizes for i in range(n)]
        h_before = s.digest(items)
        order = s.fair_collect_order(items)
        self.assertEqual(s.digest(items),h_before)
        self.assertCountEqual([r['external_id'] for r in items],
                              [r['external_id'] for r in order])
        cnt = Counter(row['research_bucket'] for row in order[:12])
        self.assertEqual(cnt['P10_ORIGINAL'],3)
        self.assertEqual(cnt['P10_GROUP'],3)
        self.assertEqual(cnt['P13_STRONG'],3)
        self.assertEqual(cnt['P13_ALIAS'],2)
        self.assertEqual(cnt['P13_SHIFT'],1)

    def test_never_adds_unknown_bucket(self):
        with self.assertRaises(ValueError):
            s.fair_collect_order([{'research_bucket':'UNVERIFIED'}])

if __name__ == '__main__':
    unittest.main()
