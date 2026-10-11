import datetime as dt
import unittest
from unittest.mock import patch

import lfa_p32_prematch_prospective_probe as p


class TestP32(unittest.TestCase):
    def test_expected_frozen_target(self):
        self.assertEqual(p.TARGET['lfa_id'],'8ey924wf8mtr950c60hmknxn8')
        self.assertEqual(p.BASELINE,288)
        self.assertEqual(p.ORDER,('calendar','h2h','injuries','lineups'))
    def test_before_kickoff(self):
        self.assertEqual(p.time_to_kickoff_minutes(dt.datetime(2026,10,10,19,0,tzinfo=dt.timezone.utc)),60)
    def test_deny_outside_window(self):
        self.assertFalse(p.allowed_phase('lineups',90))
        self.assertFalse(p.allowed_phase('lineups',-5))
        self.assertTrue(p.allowed_phase('lineups',60))
        self.assertFalse(p.allowed_phase('calendar',245))
    def test_no_t24_claim(self):
        self.assertFalse(p.allowed_phase('h2h',1440))
    def test_ledger_credit_protection(self):
        r={'phase':'calendar','target':p.TARGET,'source_plan_sha256':p.SOURCE_PLAN,
           'http_status':200,'error':None,'payload':{'success':True,'credits_remaining':287,'data':{}},
           'credits_remaining':287}
        r['payload_sha256']=p.p30.sha(r['payload'])
        self.assertEqual(p.strict_receipt('calendar',r,287),r)
        with self.assertRaises(p.StopProbe):p.strict_receipt('calendar',r,286)
        with self.assertRaises(p.StopProbe):p.strict_receipt('h2h',r,287)
    def test_reject_clock_disagreement(self):
        data=self.calendar()
        data['matches'][0]['kickoff']='21:00'
        with self.assertRaises(p.StopProbe):p.check_calendar(data)
    def test_reject_team_mismatch(self):
        data=self.calendar()
        data['matches'][0]['away']['id']='WRONG'
        with self.assertRaises(p.StopProbe):p.check_calendar(data)
    def test_reject_status_inplay(self):
        data=self.calendar()
        data['matches'][0]['status']={'status':'live'}
        with self.assertRaises(p.StopProbe):p.check_calendar(data)
    def test_accept_calendar(self):
        self.assertEqual(p.check_calendar(self.calendar())['id'],p.TARGET['lfa_id'])
    def test_match_id_rejection(self):
        with self.assertRaises(p.StopProbe):p.check_match_endpoint('injuries',{'match_id':'WRONG'})
    def test_lineup_shape_flexible(self):
        obj={'home':{'starting':[1]*11},'away':{'starting_xi':[2]*10}}
        ans=p.summarise_data('lineups',obj)
        self.assertEqual((ans['home_starting'],ans['away_starting']),(11,10))
    def test_no_key_exposure_in_receipt(self):
        self.assertNotIn('api_key',p.TARGET)
    @staticmethod
    def calendar():
        return {'date':'2026-10-10','timezone':'UTC','matches':[{
          'id':p.TARGET['lfa_id'],'kickoff':'20:00','status':{'status':'scheduled'},
          'home':{'id':p.TARGET['home_id']}, 'away':{'id':p.TARGET['away_id']},
          'league':{'id':p.TARGET['league_id']}}]}

if __name__=='__main__':unittest.main()
