from copy import deepcopy
from datetime import datetime, timezone
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.management import call_command
from django.test import SimpleTestCase

from football.research.cohort import build, classify, chronological_split, dt, horizon
from football.research.odds import normalize_markets, probabilities


def candidate():
    kickoff = '2026-09-11T18:00:00+00:00'
    fixture = dict(id=100,date=kickoff,status=dict(short='FT',elapsed=90))
    book = dict(id=1,name='Test Book',bets=[dict(id=1,name='Match Winner',values=[
        dict(value='Home',odd='2.0'),dict(value='Draw',odd='3.0'),dict(value='Away',odd='4.0')])])
    raw = dict(paging=dict(current=1,total=1),response=[dict(league=dict(id=1,season=2026),fixture=fixture,bookmakers=[book])])
    return dict(fixture_ids=['100'],state=None,
        match=dict(provider_home_team_id='10',provider_away_team_id='20',provider_league_id='1',provider_season_id='1:2026',id=1,tournament_id=1,tournament_name='League',season_id=1,season_name='2026',country='Test',
                   home_team=dict(id=1,name='Home'),away_team=dict(id=2,name='Away'),start_timestamp=kickoff,
                   status='finished',home_score=2,away_score=1,updated_at='2026-09-11T21:00:00+00:00',
                   raw_data=dict(api_football=dict(teams=dict(home=dict(id=10),away=dict(id=20)),league=dict(id=1,season=2026),fixture=fixture,goals=dict(home=2,away=1),
                                                  score=dict(fulltime=dict(home=2,away=1))))),
        snapshots=[dict(id=1,fixture_id='100',snapshot_label='T24',kickoff=kickoff,captured_at='2026-09-11T06:00:00+00:00',
                        hours_to_kickoff=12,source_updated_at=None,available=True,bookmaker_count=1,bet_count=1,raw_data=raw)])


def state(**kwargs):
    return dict(fixture_id='100',selected_kickoff='2026-09-11T18:00:00+00:00',
                first_seen_at='2026-09-10T18:00:00+00:00',first_attempted_at=None,
                attempt_started_at=None,quarantined_at=None,coverage_supported=True,**kwargs)


class ResearchCohortTests(SimpleTestCase):
    def setUp(self):
        blocker = patch('requests.sessions.Session.request',side_effect=AssertionError('No HTTP'))
        blocker.start()
        self.addCleanup(blocker.stop)
        self.c = candidate()
        self.as_of = dt('2026-09-12T14:00:00+00:00')

    def row(self):
        return classify(self.c,self.as_of)

    def test_clean_is_included(self):
        self.assertEqual(self.row()['reason'],'INCLUDED')
        self.assertEqual(self.row()['decision_at'],self.c['snapshots'][0]['captured_at'])

    def test_post_kickoff_excluded(self):
        self.c['snapshots'][0]['captured_at']='2026-09-11T19:00:00+00:00'
        self.assertIn('EXCLUDE_TEMPORAL_INVALID',self.row()['exclusion_reasons'])

    def test_quarantine_excluded(self):
        self.c['state']=state();self.c['state']['quarantined_at']='2026-09-12T00:00:00+00:00'
        self.assertEqual(self.row()['reason'],'EXCLUDE_PROVENANCE_QUARANTINE')

    def test_unsupported_excluded(self):
        self.c['state']=state();self.c['state']['coverage_supported']=False
        self.assertEqual(self.row()['reason'],'EXCLUDE_UNSUPPORTED_COVERAGE')

    def test_empty_excluded(self):
        s=self.c['snapshots'][0];s.update(available=False,bookmaker_count=0,bet_count=0,raw_data={'response':[]})
        self.assertEqual(self.row()['reason'],'EXCLUDE_NO_AVAILABLE_ODDS')

    def test_missing_outcome_excluded(self):
        self.c['match']['status']='scheduled'
        self.assertEqual(self.row()['reason'],'EXCLUDE_NO_FINAL_OUTCOME')

    def test_complete_market_recognized(self):
        self.assertEqual(self.row()['market_availability'],['1X2'])

    def test_incomplete_market_rejected(self):
        self.c['snapshots'][0]['raw_data']['response'][0]['bookmakers'][0]['bets'][0]['values'].pop()
        self.assertEqual(self.row()['reason'],'EXCLUDE_INCOMPLETE_1X2')

    def test_malformed_odds_rejected(self):
        for bad in ['NaN','Infinity','1','0','-2','garbage']:
            self.c['snapshots'][0]['raw_data']['response'][0]['bookmakers'][0]['bets'][0]['values'][0]['odd']=bad
            self.assertEqual(self.row()['reason'],'EXCLUDE_MALFORMED_MARKET')

    def test_bookmakers_not_mixed(self):
        s=self.c['snapshots'][0];books=s['raw_data']['response'][0]['bookmakers']
        other=deepcopy(books[0]);other['id']=2
        books[0]['bets'][0]['values']=books[0]['bets'][0]['values'][:2]
        other['bets'][0]['values']=other['bets'][0]['values'][2:]
        books.append(other);s.update(bookmaker_count=2,bet_count=2)
        self.assertEqual(self.row()['reason'],'EXCLUDE_INCOMPLETE_1X2')

    def test_overround(self):
        self.assertAlmostEqual(probabilities([2,3,4])['overround'],1/12)

    def test_fair_sum(self):
        self.assertAlmostEqual(sum(probabilities([2,3,4])['fair']),1)

    def test_targets(self):
        for h,a,label in [(2,1,'HOME'),(1,1,'DRAW'),(0,1,'AWAY')]:
            m=self.c['match'];m.update(home_score=h,away_score=a)
            m['raw_data']['api_football']['goals']=dict(home=h,away=a)
            m['raw_data']['api_football']['score']['fulltime']=dict(home=h,away=a)
            self.assertEqual(self.row()['outcome']['label_1x2'],label)

    def test_unsuitable_statuses(self):
        for status in ['abandoned','cancelled','awarded','postponed']:
            self.c['match']['status']=status
            self.assertEqual(self.row()['reason'],'EXCLUDE_UNSUITABLE_OUTCOME')

    def test_extra_time_penalties_friendlies_excluded(self):
        for status in ['AET','PEN']:
            self.c['match']['raw_data']['api_football']['fixture']['status']['short']=status
            self.assertEqual(self.row()['reason'],'EXCLUDE_UNSUITABLE_OUTCOME')
        self.c=candidate();self.c['match']['tournament_name']='Club Friendlies'
        self.assertEqual(self.row()['reason'],'EXCLUDE_UNSUITABLE_OUTCOME')

    def test_duplicate_source_one_excluded_row(self):
        source=dict(as_of=self.as_of.isoformat(),start='2026-09-01T00:00:00+00:00',candidates=[self.c,self.c])
        rows,m=build(source)
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]['reason'],'EXCLUDE_DUPLICATE_IDENTITY')
        self.assertEqual(m['included'],0)

    def test_horizon_boundaries(self):
        self.assertEqual([horizon(x) for x in [6,8,12,18,24,30]],['6-8','8-12','12-18','18-24','24-30','24-30'])
        self.assertEqual(horizon(30.001),'OUTSIDE_OR_MISSING')

    def test_exclusion_precedence(self):
        self.c['fixture_ids']=[];self.c['match']['status']='scheduled'
        self.assertEqual(self.row()['reason'],'EXCLUDE_FIXTURE_IDENTITY_CONFLICT')

    def test_manifest_reconciliation_and_reproducibility(self):
        source=dict(as_of=self.as_of.isoformat(),start='2026-09-01T00:00:00+00:00',candidates=[self.c])
        rows,m=build(source)
        self.assertEqual(m['included']+m['excluded'],len(rows))
        self.assertEqual((rows,m),build(deepcopy(source)))

    def test_chronological_split_and_ties(self):
        rows=[dict(match_id=i,decision_at=f'2026-09-{day:02}T00:00:00+00:00',
                   outcome=dict(observed_updated_at=f'2026-09-{day:02}T01:00:00+00:00'))
              for i,day in enumerate([4,1,3,2,3])]
        split=chronological_split(rows,'2026-09-02T00:00:00+00:00','2026-09-03T00:00:00+00:00')
        self.assertEqual([r['match_id'] for r in split['TRAIN']],[1])
        self.assertEqual([r['match_id'] for r in split['VALIDATION']],[3])
        self.assertEqual([r['match_id'] for r in split['TEST']],[2,4,0])

    def test_replay_command_no_http_or_database(self):
        source=dict(as_of=self.as_of.isoformat(),start='2026-09-01T00:00:00+00:00',candidates=[self.c])
        with TemporaryDirectory() as directory:
            path=Path(directory)/'source.json';path.write_text(json.dumps(source))
            out=Path(directory)/'export'
            call_command('build_value_research_cohort',source=str(path),output=str(out),stdout=StringIO())
            self.assertEqual(json.loads((out/'manifest.json').read_text())['included'],1)
            self.assertTrue((out/'cohort.json').exists())

    def test_missing_raw_identity_and_schedule_conflict(self):
        self.c['snapshots'][0]['raw_data']['response'][0]['fixture']={}
        self.assertIn('EXCLUDE_PROVENANCE_INVALID',self.row()['exclusion_reasons'])
        self.c=candidate();self.c['snapshots'][0]['kickoff']='2026-09-11T19:00:00+00:00'
        self.assertEqual(self.row()['reason'],'EXCLUDE_KICKOFF_CONFLICT')

    def test_outcome_must_be_known_at_asof(self):
        self.c['match']['updated_at']='2026-09-13T00:00:00+00:00'
        self.assertEqual(self.row()['reason'],'EXCLUDE_NO_FINAL_OUTCOME')

    def test_duplicate_and_suspended_market_rejected(self):
        s=self.c['snapshots'][0];bets=s['raw_data']['response'][0]['bookmakers'][0]['bets']
        bets.append(deepcopy(bets[0]));s['bet_count']=2
        self.assertEqual(self.row()['rejected_markets'][0]['reason'],'DUPLICATE_MARKET')
        self.c=candidate()
        self.c['snapshots'][0]['raw_data']['response'][0]['bookmakers'][0]['bets'][0]['values'][0]['suspended']=True
        self.assertEqual(self.row()['rejected_markets'][0]['reason'],'SUSPENDED')

    def test_optional_market_lines_not_mixed(self):
        raw=self.c['snapshots'][0]['raw_data'];bets=raw['response'][0]['bookmakers'][0]['bets']
        bets.extend([dict(id=5,name='Goals Over/Under',values=[dict(value='Over 2.5',odd='1.9'),dict(value='Under 3.5',odd='1.9')]),
                     dict(id=8,name='Both Teams Score',values=[dict(value='Yes',odd='1.9'),dict(value='No',odd='1.9')])])
        markets,rejects=normalize_markets(raw)
        self.assertEqual({m['market'] for m in markets},{'1X2','BTTS'})
        self.assertEqual(rejects[0]['reason'],'INCOMPLETE_MARKET')

    def test_split_purges_labels_not_known_before_next_partition(self):
        row=dict(match_id=1,decision_at='2026-09-01T23:00:00+00:00',
                 outcome=dict(observed_updated_at='2026-09-02T12:00:00+00:00'))
        split=chronological_split([row],'2026-09-02T00:00:00+00:00','2026-09-03T00:00:00+00:00')
        self.assertEqual(split['TRAIN'],[])
        self.assertEqual(split['PURGED'],[row])

    def test_multiple_snapshots_fail_closed_not_latest_selection(self):
        self.c['snapshots'].append(deepcopy(self.c['snapshots'][0]))
        self.assertEqual(self.row()['reason'],'EXCLUDE_DUPLICATE_IDENTITY')

    def test_unrealistic_market_flagged_not_clipped(self):
        values=self.c['snapshots'][0]['raw_data']['response'][0]['bookmakers'][0]['bets'][0]['values']
        for value in values:value['odd']='9'
        self.assertEqual(self.row()['rejected_markets'][0]['reason'],'IMPLAUSIBLE_MARKET')
        self.assertAlmostEqual(self.row()['rejected_markets'][0]['overround'],-2/3)

    def test_inconsistent_outcome_identity_excluded(self):
        self.c['match']['raw_data']['api_football']['teams']['home']['id']=999
        self.assertEqual(self.row()['reason'],'EXCLUDE_UNSUITABLE_OUTCOME')

    def test_attempt_exclusions_are_distinct(self):
        self.c['snapshots']=[]
        self.c['state']=state()
        self.assertEqual(self.row()['reason'],'EXCLUDE_LEGACY_NO_FIRST_OBSERVATION')
        self.c['state']['attempt_started_at']='2026-09-10T18:00:00+00:00'
        self.assertEqual(self.row()['reason'],'EXCLUDE_UNKNOWN_ATTEMPT_STATUS')
        self.c['state']['first_attempted_at']='2026-09-10T18:00:00+00:00'
        self.assertEqual(self.row()['reason'],'EXCLUDE_FAILED_ATTEMPT')

    def test_bad_hours_and_future_source_update_excluded(self):
        self.c['snapshots'][0]['hours_to_kickoff']=13
        self.assertEqual(self.row()['reason'],'EXCLUDE_TEMPORAL_INVALID')
        self.c=candidate();self.c['snapshots'][0]['source_updated_at']='2026-09-11T07:00:00+00:00'
        self.assertEqual(self.row()['reason'],'EXCLUDE_TEMPORAL_INVALID')

    def test_split_purges_missing_label_availability(self):
        row=dict(match_id=1,decision_at='2026-09-01T00:00:00+00:00')
        split=chronological_split([row],'2026-09-02T00:00:00+00:00','2026-09-03T00:00:00+00:00')
        self.assertEqual(split['TRAIN'],[])
        self.assertEqual(split['PURGED'],[row])
