import unittest

from lfa_p23_conflict_root_cause import (
    extract_api_raw, extract_lfa_raw, lfa_last_updated_age_hours,
    possession_50_50, shot_zero_review, summarize,
)

class TestP23(unittest.TestCase):
    def test_lfa_raw(self):
        d={"data":{"stats":[{"label":"Total Shots","home":9,"away":5},
                         {"label":"Fouls","home":1,"away":2},
                         {"label":"Possession","home":"50%","away":"50%"}]}}
        self.assertEqual(len(extract_lfa_raw(d)),2)
        self.assertEqual(extract_lfa_raw(d)[0]['away'],5)

    def test_api_raw_team_ids_and_values(self):
        d={"response":[
            {"team":{"id":202},"statistics":[{"type":"Total Shots","value":0},{"type":"Fouls","value":13}]},
            {"team":{"id":101},"statistics":[{"type":"Total Shots","value":5}]}]}
        x=extract_api_raw(d,"101","202")
        self.assertEqual(x['home'][0]['value'],5)
        self.assertEqual(x['away'][0]['value'],0)
        self.assertEqual(x['team_ids'],{'home':'101','away':'202'})

    def test_wrong_id_ignored(self):
        d={"response":[{"team":{"id":999},"statistics":[{"type":"Shots on Goal","value":1}]}]}
        self.assertFalse(extract_api_raw(d,'101','202')['away'])

    def test_missing_stats(self):
        self.assertEqual(extract_lfa_raw({"data":{}}),[])
        self.assertEqual(extract_api_raw({"response":[]},'1','2')['home'],[])

    def test_age_parse(self):
        self.assertEqual(lfa_last_updated_age_hours({"last_updated":"2026-10-10 09:00:00 UTC"},"2026-10-10T10:30:00+00:00"),1.5)

    def test_age_not_kickoff(self):
        self.assertIsNone(lfa_last_updated_age_hours({"last_updated":"wrong"},"2026-10-10T10:30:00+00:00"))

    def test_5050_true(self):
        self.assertTrue(possession_50_50({'possession':(50.0,50.0)}))

    def test_5050_false(self):
        self.assertFalse(possession_50_50({'possession':(51.0,49.0)}))

    def test_shots_sot_zero_warning(self):
        self.assertEqual(shot_zero_review({'shots':(4,0),'shots_on_target':(1,1)}),['away_ZERO_SHOTS_POSITIVE_SOT'])

    def test_summary(self):
        rows=[{'lfa_possession_50_50':True,'api_possession_50_50':False,'api_possession':(54,46),'outside_tolerance':2},
              {'lfa_possession_50_50':False,'api_possession_50_50':True,'api_possession':(50,50),'outside_tolerance':0}]
        s=summarize(rows)
        self.assertEqual(s['ALL_VALID_PAIRS'],2)
        self.assertEqual(s['GAMES_OUTSIDE_TOLERANCE'],1)
        self.assertEqual(s['LFA_50_50_WHEN_API_DIFFERS'],1)

if __name__=='__main__':
    unittest.main()
