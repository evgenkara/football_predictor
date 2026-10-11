import sys
import unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
import lfa_p20b_field_agreement as p

class TestFieldAgreement(unittest.TestCase):
    def test_equal_values(self):
        r = p.compare_field('shots',(10,12),(10,12))
        self.assertEqual(r['exact_values'],2)
        self.assertEqual(r['within_tolerance_values'],2)
    def test_value_differences(self):
        r = p.compare_field('corners',(2,5),(5,5))
        self.assertEqual(r['abs_diff'],[3,0])
        self.assertEqual(r['within_tolerance_values'],1)
    def test_possession_tolerance(self):
        r = p.compare_field('possession',(49,51),(51,49))
        self.assertEqual(r['within_tolerance_values'],2)
    def test_detect_impossible_shots(self):
        self.assertEqual(p.sanity({'shots':(3,10),'shots_on_target':(4,8)}),['HOME_SOT_EXCEEDS_SHOTS'])
    def test_detect_possession_sum(self):
        self.assertIn('POSSESSION_SUM_NOT_100',p.sanity({'possession':(49,45)}))
    def test_clean_sanity(self):
        self.assertEqual(p.sanity({'shots':(15,13),'shots_on_target':(5,4),'possession':(50,50)}),[])
    def test_no_data_not_accused(self):
        self.assertEqual(p.sanity({}),[])
    def test_require_paired_input(self):
        with self.assertRaises(ValueError):p.compare_field('shots',(1,),(1,2))

if __name__=='__main__':unittest.main()
