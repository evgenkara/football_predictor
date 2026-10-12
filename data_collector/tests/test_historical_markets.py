"""Synthetic fixtures only. No third-party raw archive is distributed with tests."""
from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

from django.core.management import call_command
from django.test import SimpleTestCase
from football.research.historical_markets.audit import build, verify_notes
from football.research.historical_markets.matching import Matcher
from football.research.historical_markets.markets import normalize_markets, market_features, PINNACLE_WARNING
from football.research.historical_markets.normalize import normalize_row
from football.research.historical_markets.schemas import read_csv, specifications, parse_date
from football.research.historical_markets.source import sha, write_json, fetch, official


MAP={'E0':dict(country='England',provider_league_id='39',internal_tournament_id=40)}
ENTRY=dict(path='mmz4281/2425/E0.csv',season='2425',division='E0',country='England',schema_family='EUROPEAN_SEASON_CSV')
VALUES=dict(Div='E0',Date='07/08/2024',HomeTeam='Alpha',AwayTeam='Beta',FTHG='2',FTAG='1',FTR='H',B365H='2',B365D='3.5',B365A='4')


def row(values=None):
    values=deepcopy(values or VALUES)
    return normalize_row(dict(source_row=2,values=values,structural_flags=[]),ENTRY,specifications(values,'2425'))


def identity(mid=1):
    return {'match_id':mid,'external_id':str(100+mid),'match__tournament_id':40,'match__season_id':10,
        'match__start_timestamp':'2024-08-07T18:00:00+00:00','match__status':'finished',
        'match__home_team_id':1,'match__away_team_id':2,'match__home_team__name':'Alpha','match__away_team__name':'Beta',
        'match__home_score':2,'match__away_score':1,
        'match__raw_data__api_football__league':dict(id=39,country='England',season=2024),
        'match__raw_data__api_football__fixture':dict(id=100+mid,date='2024-08-07T18:00:00+00:00',status=dict(short='FT',elapsed=90)),
        'match__raw_data__api_football__teams':dict(home=dict(id=10,name='Alpha'),away=dict(id=20,name='Beta')),
        'match__raw_data__api_football__goals':dict(home=2,away=1),
        'match__raw_data__api_football__score':dict(fulltime=dict(home=2,away=1))}


class HistoricalMarketTests(SimpleTestCase):
    def setUp(self):
        for target in ('requests.sessions.Session.request','football.research.historical_markets.source.build_opener'):
            p=patch(target,side_effect=AssertionError('External HTTP forbidden'));p.start();self.addCleanup(p.stop)

    def test_recent_and_legacy_timing(self):
        self.assertEqual(specifications(['B365H'],'2425')[0]['temporal_class'],'EARLY_COLLECTED')
        self.assertEqual(specifications(['B365H'],'1011')[0]['temporal_class'],'PRE_CLOSING')
        self.assertEqual(specifications(['PSCH'],'1819')[0]['temporal_class'],'CLOSING')

    def test_schema_detection(self):
        with TemporaryDirectory() as d:
            p=Path(d)/'sample.csv';p.write_text('Div,Date,HomeTeam,AwayTeam,FTHG,FTAG,FTR\nE0,07/08/24,Alpha,Beta,2,1,H\n')
            records,info=read_csv(p,'2425')
            self.assertEqual(len(records),1);self.assertFalse(info['file_flags'])
            self.assertEqual(info['schema_family'],'EUROPEAN_EARLY_AND_CLOSING')

    def test_same_header_separate_semantic_fingerprints(self):
        with TemporaryDirectory() as d:
            p=Path(d)/'sample.csv';p.write_text('Div,Date,HomeTeam,AwayTeam,B365H,B365D,B365A\n')
            _,a=read_csv(p,'1819');_,b=read_csv(p,'1920')
            self.assertEqual(a['schema_fingerprint'],b['schema_fingerprint'])
            self.assertNotEqual(a['interpretation_sha256'],b['interpretation_sha256'])

    def test_exact_match(self):
        self.assertEqual(Matcher([identity()],MAP,{}).match(row())['method'],'MATCH_EXACT')

    def test_verified_alias(self):
        r=row();r['home_original']='A Town'
        alias={'England':{'a town':{'provider_team_id':'10'}}}
        self.assertEqual(Matcher([identity()],MAP,alias).match(r)['method'],'MATCH_VERIFIED_ALIAS')

    def test_ambiguous_even_if_only_one_score_matches(self):
        other=identity(2);other['match__home_score']=9
        result=Matcher([identity(),other],MAP,{}).match(row())
        self.assertEqual(result['method'],'MATCH_AMBIGUOUS');self.assertFalse(result['accepted'])

    def test_raw_fulltime_conflict_rejected(self):
        c=identity();c['match__raw_data__api_football__score']['fulltime']['away']=0
        m=Matcher([c],MAP,{}).match(row())
        self.assertEqual(m['method'],'MATCH_CONFLICT');self.assertIn('RESULT_CONFLICT',m['reason'])

    def test_date_only_and_adjacent_date_review_only(self):
        r=row();self.assertIsNone(r['source_time']);self.assertIsNone(r['source_kickoff_at'])
        r['source_date']='2024-08-08'
        m=Matcher([identity()],MAP,{}).match(r)
        self.assertFalse(m['accepted']);self.assertEqual(len(m['candidates']),1)

    def test_no_fabricated_timestamp(self):
        r=row()
        self.assertIsNone(r['source_timezone'])
        self.assertTrue(all(o['captured_at'] is None and o['source_capture_timestamp'] is None for o in r['observations']))

    def test_early_and_closing_separate(self):
        v=dict(VALUES,B365CH='1.9',B365CD='3.6',B365CA='4.1')
        observations=row(v)['observations']
        self.assertEqual({o['temporal_class'] for o in observations},{'EARLY_COLLECTED','CLOSING'})
        self.assertEqual(len(observations),2)

    def test_books_never_mixed(self):
        v=dict(VALUES);v.pop('B365A');v['WHA']='4'
        self.assertTrue(all(not o['complete'] for o in row(v)['observations']))

    def test_complete_1x2_probabilities(self):
        o=row()['observations'][0]
        self.assertTrue(o['complete']);self.assertTrue(o['clean']);self.assertAlmostEqual(sum(o['fair']),1)

    def test_incomplete_rejected(self):
        v=dict(VALUES);v['B365A']=''
        self.assertIn('INCOMPLETE_MARKET',row(v)['observations'][0]['quality_flags'])

    def test_malformed_rejected(self):
        for bad in ('1','0','NaN','inf','abc'):
            self.assertIn('MALFORMED_ODDS',row(dict(VALUES,B365A=bad))['observations'][0]['quality_flags'])

    def test_pinnacle_warning_exact_cutoff(self):
        v={'PSH':'2','PSD':'3.5','PSA':'4','B365H':'2','B365D':'3.5','B365A':'4'};specs=specifications(v,'2526')
        for day,warning in [('2025-07-22',False),('2025-07-23',True),('2026-01-01',True)]:
            obs=normalize_markets(v,specs,day)
            pinnacle=next(o for o in obs if o['name']=='Pinnacle')
            self.assertEqual(PINNACLE_WARNING in pinnacle['quality_flags'],warning)
            self.assertTrue(next(o for o in obs if o['name']=='Bet365')['clean'])
            self.assertTrue(pinnacle['complete'])

    def test_outcomes_do_not_enter_features(self):
        o=row()['observations'][0];expected=market_features(o)
        o.update(result_target_only={'label':'AWAY'},post_event_identity_check=True)
        self.assertEqual(market_features(o),expected)
        self.assertNotIn('result_target_only',expected)

    def test_matching_deterministic(self):
        a=identity();b=identity(2)
        self.assertEqual(Matcher([a,b],MAP,{}).match(row()),Matcher([b,a],MAP,{}).match(row()))

    def test_source_result_and_identity_conflicts(self):
        self.assertEqual(Matcher([identity()],MAP,{}).match(row(dict(VALUES,FTR='A')))['method'],'MATCH_CONFLICT')
        c=identity();c['match__raw_data__api_football__fixture']['id']=999
        self.assertFalse(Matcher([c],MAP,{}).match(row())['accepted'])

    def test_extra_league_name_not_silently_mapped(self):
        r=row();r['source_league']='Cup';r['source_country']='England'
        mapping=deepcopy(MAP);mapping['E0']['allowed_source_leagues']=['Premier League']
        self.assertEqual(Matcher([identity()],mapping,{}).match(r)['reason'],'SOURCE_COMPETITION_CONFLICT')

    def test_invalid_date_and_season(self):
        with self.assertRaises(ValueError):parse_date('2024-08-07')
        self.assertIn('MISSING_OR_INVALID_DATE',row(dict(VALUES,Date=''))['source_flags'])

    def test_asian_handicap_has_line_and_no_false_binary_probabilities(self):
        v={'AHh':'-0.25','B365AHH':'1.9','B365AHA':'1.9'}
        o=normalize_markets(v,specifications(v,'2425'),'2024-08-07')[0]
        self.assertTrue(o['clean']);self.assertEqual(o['handicap_home'],-.25);self.assertIsNone(o['fair'])
        del v['AHh'];self.assertFalse(normalize_markets(v,specifications(v,'2425'),'2024-08-07')[0]['complete'])

    def test_underround_and_extreme_overround_retained(self):
        for price,flag in [('9','UNDERROUND'),('1.1','EXTREME_OVERROUND')]:
            o=row(dict(VALUES,B365H=price,B365D=price,B365A=price))['observations'][0]
            self.assertTrue(o['complete']);self.assertFalse(o['clean']);self.assertIn(flag,o['quality_flags'])

    def test_aggregate_not_bookmaker(self):
        v={'MaxH':'2','MaxD':'3.5','MaxA':'4'}
        self.assertEqual(specifications(v,'2425')[0]['identity_kind'],'MARKET_AGGREGATE')

    def test_duplicate_columns_fail_closed(self):
        with TemporaryDirectory() as d:
            p=Path(d)/'s.csv';p.write_text('Date,HomeTeam,AwayTeam,B365H,B365H\n07/08/24,Alpha,Beta,2,3\n')
            r,s=read_csv(p,'2425');self.assertIn('DUPLICATE_COLUMNS',r[0]['structural_flags'])
            self.assertNotIn('B365H',r[0]['values'])

    def test_undocumented_fields_stay_unmapped(self):
        self.assertEqual(specifications(['BFE>2.5','BFE<2.5','SKBH'],'2425'),[])

    def test_same_bookmaker_duplicate_prefixes_rejected(self):
        v={p+s:value for p in ('P','PS') for s,value in [('H','2'),('D','3.5'),('A','4')]}
        obs=normalize_markets(v,specifications(v,'2425'),'2024-08-07')
        self.assertTrue(all('DUPLICATE_BOOKMAKER_FAMILY' in o['quality_flags'] for o in obs))

    def test_raw_paths_ignored(self):
        import subprocess
        result=subprocess.run(['git','check-ignore','research/sources/football_data/synthetic.csv'],capture_output=True,text=True)
        self.assertEqual(result.returncode,0)

    def test_cache_hit_no_http(self):
        with TemporaryDirectory() as d:
            p=Path(d)/'notes.txt';p.write_bytes(b'synthetic')
            meta=dict(sha256=sha(p.read_bytes()),bytes=p.stat().st_size)
            write_json(p.with_suffix('.txt.metadata.json'),meta)
            self.assertEqual(fetch('notes.txt',Path(d)),meta)
        with self.assertRaises(ValueError):official('https://unofficial.example/file.csv')

    def test_notes_changes_require_review(self):
        with TemporaryDirectory() as d:
            (Path(d)/'notes.txt').write_text('different dictionary')
            with self.assertRaises(ValueError):verify_notes(d)

    def test_corrupt_cache_repair_preserves_valid_archived_bytes(self):
        with TemporaryDirectory() as d:
            root=Path(d);current=root/'notes.txt';prior=b'original valid bytes'
            current.write_bytes(b'local corruption')
            write_json(current.with_suffix('.txt.metadata.json'),dict(sha256=sha(prior),bytes=len(prior)))
            archived=root/'versions'/sha(prior)/'notes.txt'
            archived.parent.mkdir(parents=True);archived.write_bytes(prior)
            response=MagicMock();response.url='https://www.football-data.co.uk/notes.txt'
            response.read.return_value=b'new official bytes';response.headers={}
            response.__enter__.return_value=response
            with patch('football.research.historical_markets.source.build_opener') as opener:
                opener.return_value.open.return_value=response
                meta=fetch('notes.txt',root)
            self.assertEqual(archived.read_bytes(),prior)
            self.assertEqual(current.read_bytes(),b'new official bytes')
            self.assertEqual(meta['sha256'],sha(current.read_bytes()))

    def make_source(self,root,duplicate=False):
        csvpath=root/ENTRY['path'];csvpath.parent.mkdir(parents=True)
        columns=list(VALUES);line=','.join(VALUES.values())+'\n'
        csvpath.write_text(','.join(columns)+'\n'+line*(2 if duplicate else 1))
        meta=dict(url='https://www.football-data.co.uk/'+ENTRY['path'],retrieved_at='2026-09-12T00:00:00Z',
            bytes=csvpath.stat().st_size,sha256=sha(csvpath.read_bytes()),last_modified=None,etag=None)
        write_json(csvpath.with_suffix('.csv.metadata.json'),meta)
        write_json(root/'discovery.json',dict(files=[ENTRY]))
        identities=root/'identities.jsonl';identities.write_text(json.dumps(identity())+'\n')
        write_json(identities.with_suffix('.metadata.json'),dict(rows=1,sha256=sha(identities.read_bytes()),retrieved_at='2026-09-12T00:00:00Z'))
        return identities

    def test_manifest_reconciliation_and_duplicate_source_rows(self):
        for duplicate in (False,True):
            with TemporaryDirectory() as d, patch('football.research.historical_markets.audit.verify_notes',return_value='synthetic'):
                root=Path(d);ids=self.make_source(root,duplicate)
                r=build(root,ids,root/'out')
                self.assertEqual(r['source_rows'],2 if duplicate else 1)
                self.assertEqual(r['matching']['matched'],0 if duplicate else 1)
                self.assertEqual(r['matching']['MATCH_CONFLICT'],2 if duplicate else 0)

    def test_replay_byte_identical_and_command_no_http_or_database(self):
        with TemporaryDirectory() as d, patch('football.research.historical_markets.audit.verify_notes',return_value='synthetic'):
            root=Path(d);ids=self.make_source(root)
            a=build(root,ids,root/'one');b=build(root,ids,root/'two')
            for name in ('cohort.jsonl.gz','matching_audit.jsonl.gz'):
                self.assertEqual(a['artifacts'][name]['sha256'],b['artifacts'][name]['sha256'])
            out=StringIO()
            call_command('build_historical_market_cohort',source_root=str(root),identities=str(ids),report_only=True,stdout=out)
            self.assertIn('MATCH_EXACT',out.getvalue())
