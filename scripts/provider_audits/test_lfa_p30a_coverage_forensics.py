import unittest
import copy
from lfa_p30a_coverage_forensics import extract_fields, checksum, audit, EXPECTED_PLAN

class FieldAuditTests(unittest.TestCase):
    def test_core_and_xg(self):
        data={'stats':[
            {'label':'Total Shots','home':'10','away':'9'},
            {'label':'Shots on Target','home':'4','away':'3'},
            {'label':'Corners','home':'6','away':'5'},
            {'label':'Possession','home':'50','away':'50'},
            {'label':'Expected Goals (xG)','home':'0.72','away':'1.12'}]}
        fields,issues=extract_fields(data)
        self.assertEqual(fields['xg'],(.72,1.12))
        self.assertEqual(issues,[])
        self.assertEqual(len(fields),5)
    def test_missing_values_not_zero(self):
        fields,issues=extract_fields({'stats':[{'label':'Total Shots','home':'-','away':'0'}]})
        self.assertEqual(fields,{})
        self.assertEqual(issues,['INVALID_SHOTS'])
    def test_missing_rows(self):
        f,issues=extract_fields({})
        self.assertEqual(f,{})
        self.assertIn('NO_STAT_ROWS',issues)
    def test_conflicting_duplicates(self):
        f,issues=extract_fields({'stats':[{'label':'Corners','home':'1','away':'2'},
            {'label':'Corners','home':'3','away':'2'}]})
        self.assertEqual(f['corners'],(1,2))
        self.assertIn('DUPLICATE_CONFLICT_CORNERS',issues)
    def test_sanity(self):
        f,issues=extract_fields({'stats':[{'label':'Total Shots','home':'1','away':'2'},
            {'label':'Shots on Target','home':'3','away':'0'},
            {'label':'Possession','home':'55','away':'55'}]})
        self.assertIn('SHOTS_ON_TARGET_OVER_TOTAL',issues)
        self.assertIn('POSSESSION_NOT_100',issues)
    def test_incorrect_type(self):
        f,issues=extract_fields({'stats':{'bad':'rows'}})
        self.assertEqual(issues,['INVALID_STATS_CONTAINER'])
    def test_bool_and_negative_rejected(self):
        f,issues=extract_fields({'stats':[{'label':'Total Shots','home':True,'away':-1}]})
        self.assertNotIn('shots',f)
    def test_plan_hash_refuses_modified_targets(self):
        with self.assertRaisesRegex(ValueError,'manifest'):
            audit({'plan_sha256':EXPECTED_PLAN,'targets':[{'kind':'detail','key':'not-real'}]}, {}, set())

if __name__=='__main__': unittest.main()
