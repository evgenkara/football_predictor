import unittest
import lfa_p17_maturity_identity as x

class P17Helpers(unittest.TestCase):
    def test_time_assumption(self):
        self.assertIsNone(x.parse_dt('2026-10-09 12:30:00'))
        self.assertEqual(x.parse_dt('2026-10-09 12:30:00', True).hour, 12)
    def test_stat_label_parser(self):
        p = x.lfa_paired({'stats':[
            {'label': 'Total Shots', 'home': 12, 'away': 13},
            {'label': 'Shots on Target', 'home': 5, 'away': 2},
            {'label': 'Possession', 'home':'0%', 'away':'100%'},
            {'label': 'Corners', 'home': 0, 'away': 7}]})
        self.assertTrue(x.full_core(p))
    def test_no_xg(self):
        self.assertNotIn('expected_goals', x.lfa_paired({'stats':[{'label':'Corners','home':0,'away':0}]}))
    def test_api_raw_reject_duplicate_team(self):
        block = {'team':{'id':1},'statistics':[{'type':'Total Shots','value':10}]}
        self.assertFalse(x.api_raw_paired({'response':[block,block]}))
    def test_api_raw_complete(self):
        def b(i):
            return {'team':{'id':i},'statistics':[
                {'type':'Total Shots','value':11},
                {'type':'Shots on Goal','value':4},
                {'type':'Corner Kicks','value':3},
                {'type':'Ball Possession','value':'50%'}]}
        self.assertTrue(x.full_core(x.api_raw_paired({'response':[b(1),b(2)]})))
    def test_women_variant_flags(self):
        self.assertEqual(x.variant_warnings('Andorra W','Faroe Islands W','Andorra','Faroe Islands'),
                         ['HOME_WOMEN_UNMARKED_IN_LFA','AWAY_WOMEN_UNMARKED_IN_LFA'])
    def test_youth_variant_flags(self):
        self.assertIn('HOME_YOUTH_UNMARKED_IN_LFA',
                      x.variant_warnings('Almaz Antey U19','Krasnodar U19','Almaz-Antey','Krasnodar U19'))
    def test_lag(self):
        a=x.parse_dt('2026-10-09T10:00:00Z')
        b=x.parse_dt('2026-10-10T10:00:00Z')
        self.assertEqual(x.lag_hours(a,b),24.0)
    def test_no_django_side_effects_import(self):
        self.assertTrue(callable(x.run))

if __name__=='__main__':
    unittest.main()
