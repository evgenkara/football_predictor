"""Deterministic archive state, quota, reporting and bounded repair tests; no HTTP."""
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone as dt_timezone
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase
from django.utils import timezone

from data_collector.api_football.archive_policy import BUDGETS, CURSOR_KEY, RAW_TYPES, completion_blockers
from data_collector.api_football.archive_repair import ArchiveRepairCollector, repair_plan, validate_repair_response
from data_collector.api_football.global_collector import GlobalApiFootballCollector
from data_collector.api_football.quota import DailyQuota, QuotaPaused
from data_collector.models import ApiFootballHistoricalCursor
from data_collector.services.archive_audit import classify_normalization_error, read_quota, status_lines
from data_collector.services.archive_log_audit import audit_archive_logs
from data_collector.tests.test_api_football_global import make_cursor
from data_collector.tests.test_api_football_prospective import FakeClient, ProspectiveCollectorTestBase
from football.models import ExternalTeamId, RawMatchData


def complete_cursor():
    c=make_cursor(phase='complete');c.next_date=date(2023,12,31);c.dates_completed=2;c.completed_at=timezone.now()
    return c


class NoHTTP:
    def block_http(self):
        for name in ('requests.sessions.Session.request','urllib.request.OpenerDirector.open'):
            p=patch(name,side_effect=AssertionError('External HTTP forbidden'));p.start();self.addCleanup(p.stop)


class ArchiveStateTests(NoHTTP, SimpleTestCase):
    def setUp(self):self.block_http()

    def test_exact_completed_boundary(self):
        self.assertEqual(completion_blockers(complete_cursor()),[])

    def test_date_before_start_is_exact_one_day_sentinel(self):
        c=complete_cursor();c.next_date-=timedelta(days=1)
        self.assertIn('invalid_completion_sentinel',completion_blockers(c))

    def test_phase_alone_cannot_assert_complete(self):
        c=complete_cursor();c.dates_completed=1
        self.assertIn('incomplete_day_count',completion_blockers(c))
        c.dates_completed=2;c.current_fixture_ids=['7']
        self.assertIn('unfinished_fixture_block',completion_blockers(c))
        c.current_fixture_ids=[];c.completed_at=None
        self.assertIn('missing_completion_timestamp',completion_blockers(c))

    def test_completion_cannot_erase_a_pending_block_below_start(self):
        c=complete_cursor();c.phase='details';c.current_fixture_ids=['7']
        with self.assertRaises(RuntimeError):GlobalApiFootballCollector(cursor=c,client=FakeClient())._mark_complete()
        self.assertEqual(c.current_fixture_ids,['7']);c.save.assert_not_called()

    def test_completed_collector_is_noop_across_repeated_runs(self):
        c=complete_cursor();before=deepcopy({k:v for k,v in vars(c).items() if k!='save'})
        for _ in range(2):
            client=FakeClient();result=GlobalApiFootballCollector(cursor=c,client=client).run()
            self.assertEqual(result['requests_this_run'],0);self.assertEqual(client.calls,[])
        self.assertEqual(before,{k:v for k,v in vars(c).items() if k!='save'});c.save.assert_not_called()

    def test_invalid_complete_collector_cannot_fetch_or_clear_block(self):
        c=complete_cursor();c.current_fixture_ids=['7'];client=FakeClient()
        with self.assertRaises(RuntimeError):GlobalApiFootballCollector(cursor=c,client=client).run()
        self.assertEqual(client.calls,[]);self.assertEqual(c.current_fixture_ids,['7'])

    @patch('data_collector.management.commands.collect_api_football_global.ApiFootballHistoricalCursor')
    @patch('data_collector.management.commands.collect_api_football_global.GlobalApiFootballCollector',side_effect=AssertionError('No client'))
    def test_completed_command_does_not_construct_client(self,collector,model):
        model.objects.filter.return_value.first.return_value=complete_cursor()
        out=StringIO();call_command('collect_api_football_global',stdout=out)
        self.assertIn('Backfill requests this run: 0',out.getvalue());collector.assert_not_called()

    @patch('data_collector.management.commands.collect_api_football_global.ApiFootballHistoricalCursor')
    def test_missing_cursor_does_not_bootstrap_archive(self,model):
        model.objects.filter.return_value.first.return_value=None
        with self.assertRaisesMessage(CommandError,'missing_cursor'):call_command('collect_api_football_global')
        model.objects.create.assert_not_called()

    @patch('data_collector.management.commands.collect_api_football_global.ApiFootballHistoricalCursor')
    def test_reset_is_disabled_without_deleting_cursor(self,model):
        with self.assertRaisesMessage(CommandError,'reset is disabled'):call_command('collect_api_football_global',reset_cursor=True)
        model.objects.filter.assert_not_called()

    @patch('data_collector.management.commands.backfill_api_football.ApiFootballClient', side_effect=AssertionError('No legacy client'))
    def test_legacy_mass_backfill_cannot_bypass_repair_only_policy(self, client):
        with self.assertRaisesMessage(CommandError, 'Legacy mass backfill disabled'):
            call_command('backfill_api_football', budget=100, season=2024)
        client.assert_not_called()

    def test_repair_response_fail_closed_for_identity_and_missing_rows(self):
        kickoff=datetime(2024,1,1,12,tzinfo=dt_timezone.utc)
        expected={'7':dict(kickoff=kickoff,home='10',away='20')}
        data=dict(response=[dict(fixture=dict(id=7,date=kickoff.isoformat()),teams=dict(home=dict(id=10),away=dict(id=20)))])
        validate_repair_response(data,expected)
        for variant in ('team','date','missing','duplicate','extra','shape','row_shape','team_shape'):
            bad=deepcopy(data)
            if variant=='team':bad['response'][0]['teams']['away']['id']=99
            if variant=='date':bad['response'][0]['fixture']['date']='2024-01-02T12:00:00Z'
            if variant=='missing':bad['response']=[]
            if variant=='duplicate':bad['response']*=2
            if variant=='extra':bad['response'][0]['fixture']['id']=8
            if variant=='shape':bad['response'][0]['players']='invalid'
            if variant=='row_shape':bad['response']=[None]
            if variant=='team_shape':bad['response'][0]['teams']['home']='invalid'
            with self.subTest(variant=variant),self.assertRaises(ValueError):validate_repair_response(bad,expected)

    def test_statistics_identity_error_preserved_even_if_arrays_empty(self):
        match=SimpleNamespace(home_team_id=1,away_team_id=2,start_timestamp=datetime(2024,1,3,tzinfo=dt_timezone.utc),pk=5,
            home_team=SimpleNamespace(name='Home'),away_team=SimpleNamespace(name='Away'),raw_data={'api_football':{'fixture':{'id':7}}})
        raw=SimpleNamespace(pk=9,match=match,data={'response':[{'team':{'id':10},'statistics':[]},{'team':{'id':99},'statistics':[]}]},normalization_attempts=3,normalization_error='identity mismatch')
        r=classify_normalization_error(raw,{1:{'10'},2:{'20'}},datetime(2024,1,1,tzinfo=dt_timezone.utc),datetime(2024,1,3,tzinfo=dt_timezone.utc))
        self.assertEqual(r['classification'],'IDENTITY_CONFLICT');self.assertFalse(r['in_archive'])
        self.assertEqual(r['statistics_array_lengths'],[0,0])
        raw.data=[]
        self.assertEqual(classify_normalization_error(raw,{1:{'10'},2:{'20'}},match.start_timestamp,match.start_timestamp)['classification'],'UNSUPPORTED_SOURCE_SHAPE')

    @patch('data_collector.services.archive_audit.read_quota',return_value=dict(used={'historical':1398},remaining=4469))
    def test_status_keeps_completion_day_usage_and_labels_backlog_asof(self,quota):
        c=complete_cursor()
        with TemporaryDirectory() as d:
            p=Path(d)/'report.json';p.write_text(json.dumps(dict(cursor={'completed_at':c.completed_at.isoformat()},repair_backlog=0,as_of='2026-09-13T00:00:00Z')))
            lines=status_lines(c,p)
        self.assertIn('Historical archive: COMPLETE',lines);self.assertIn('Historical mode: REPAIR_ONLY',lines)
        self.assertIn('Backfill requests today: 1398',lines)
        self.assertTrue(any('Repair backlog: 0 (audited' in s for s in lines))

    def test_next_day_report_does_not_mutate_quota(self):
        now=datetime(2026,9,14,tzinfo=dt_timezone.utc)
        with TemporaryDirectory() as d:
            p=Path(d)/'quota.json';p.write_text(json.dumps(dict(day='2026-09-13',used={'historical':1398},remaining=4469)))
            old=p.read_bytes();r=read_quota(p,now)
            self.assertEqual(r['used'],{});self.assertIsNone(r['remaining']);self.assertEqual(p.read_bytes(),old)

    @patch('data_collector.management.commands.audit_api_football_archive.audit_archive')
    def test_audit_command_no_http_and_compact_manifest(self,audit):
        audit.return_value=dict(archive_status='CLOSED',repair_backlog=0,completion_blockers=[],budget_mode='LIVE_RESEARCH')
        with TemporaryDirectory() as d:
            p=Path(d)/'report.json';call_command('audit_api_football_archive',output=p,stdout=StringIO())
            self.assertEqual(json.loads(p.read_text()),audit.return_value)

    def test_stage_aware_log_counters_exclude_health_headlines(self):
        with TemporaryDirectory() as d:
            Path(d,'api_football_unattended.log').write_text('''GLOBAL API-FOOTBALL HISTORICAL BACKFILL
Next date: 2024-01-02
Details pending: 2/8
Batch: 2 | saved: 2
DATE COMPLETE: 2024-01-02
DISCOVERY 2024-01-01
Fixtures discovered: 5
Details pending: 3/5
Batch: 3 | saved: 3
DATE COMPLETE: 2024-01-01
RESULT
fixtures_discovered 13
detailed_saved 9
dates_completed 2
detail_batches 3
next_date 2023-12-31
phase complete
Fixtures discovered: 13
''')
            r=audit_archive_logs(d)
            self.assertEqual(r['logged_discovered'],5)
            self.assertEqual(r['already_present_by_day'],{'2024-01-02':2,'2024-01-01':2})
            self.assertEqual(r['discovered_minus_detailed'],4);self.assertEqual(r['unattributed_counter_difference'],0)


class LiveBudgetTests(NoHTTP, SimpleTestCase):
    def setUp(self):
        self.block_http();self.temp=TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        limit = patch.dict("os.environ", {"API_FOOTBALL_DAILY_LIMIT": "7500"})
        limit.start();self.addCleanup(limit.stop)
        self.path=Path(self.temp.name)/'quota.json'

    def seed(self,remaining,used=None):
        self.path.write_text(json.dumps(dict(day=timezone.now().date().isoformat(),remaining=remaining,used=used or {})))

    def charge(self,consumer):return DailyQuota(self.path,consumer,BUDGETS).charge(500)

    def test_new_maxima_and_safety_reserve(self):
        self.assertEqual(sum(BUDGETS.values()),6300);self.assertEqual(BUDGETS['historical'],0)
        self.assertEqual(7500-1000-sum(BUDGETS.values()),200)

    def test_backfill_zero_and_existing_usage_not_refunded(self):
        self.seed(4469,{'historical':1398});old=self.path.read_bytes()
        with self.assertRaisesRegex(QuotaPaused,'consumer_daily_budget'):self.charge('historical')
        self.assertEqual(json.loads(self.path.read_text()),json.loads(old))

    def test_repair_protects_every_unspent_live_budget(self):
        self.seed(7201);self.charge('historical_repair')
        with self.assertRaisesRegex(QuotaPaused,'daily_reserve'):self.charge('historical_repair')
        self.assertEqual(self.charge('recent')[1],7199)

    def test_unused_repair_allocation_is_not_reserved_from_live(self):
        self.seed(1001,{k:v for k,v in BUDGETS.items() if k not in ('recent','historical_repair')})
        self.assertEqual(self.charge('recent')[1],1000)
        with self.assertRaisesRegex(QuotaPaused,'daily_reserve'):self.charge('recent')

    def test_repair_daily_max_cannot_borrow_freed_backfill_capacity(self):
        self.seed(7500,{'historical_repair':100})
        with self.assertRaisesRegex(QuotaPaused,'consumer_daily_budget'):self.charge('historical_repair')

    def test_odds_allocation_protected_from_other_live_consumers(self):
        self.seed(4100)
        with self.assertRaisesRegex(QuotaPaused,'daily_reserve'):self.charge('predictions')
        self.assertEqual(self.charge('odds')[1],4099)


class RepairDatabaseTests(NoHTTP, ProspectiveCollectorTestBase):
    def setUp(self):
        super().setUp();self.block_http()
        start=self.now.date()-timedelta(days=5);end=self.now.date()-timedelta(days=1)
        self.cursor=ApiFootballHistoricalCursor.objects.create(key=CURSOR_KEY,start_date=start,end_date=end,next_date=start-timedelta(days=1),phase='complete',dates_completed=5,completed_at=self.now,current_fixture_ids=[])
        ExternalTeamId.objects.create(team=self.home,provider='api_football',external_id='10')
        ExternalTeamId.objects.create(team=self.away,provider='api_football',external_id='20')

    def test_post_archive_not_a_historical_repair_gap(self):
        match,link=self.make_fixture(24)
        with self.assertRaisesRegex(ValueError,'outside historical repair'):repair_plan(self.cursor,[link.external_id])

    def test_complete_empty_envelopes_are_not_repair_gaps(self):
        match,link=self.make_fixture(-72)
        for kind in RAW_TYPES:RawMatchData.objects.create(match=match,provider='api_football',data_type=kind,data={'response':[]})
        self.assertEqual(repair_plan(self.cursor,[link.external_id]),[])

    def test_missing_block_plan_and_storage_do_not_overwrite_existing_data(self):
        match,link=self.make_fixture(-72)
        raw=RawMatchData.objects.create(match=match,provider='api_football',data_type='fixture',data={'original':True})
        before=dict(vars(match));original_raw=raw.fetched_at
        plan=repair_plan(self.cursor,[link.external_id]);self.assertEqual(len(plan[0]['missing_types']),4)
        collector=ArchiveRepairCollector(client=FakeClient())
        row=dict(fixture=dict(id=int(link.external_id),date=match.start_timestamp.isoformat()),teams=dict(home=dict(id=10),away=dict(id=20)))
        collector._store_detail_batch([link.external_id],dict(response=[row]))
        raw.refresh_from_db();match.refresh_from_db()
        self.assertEqual(raw.data,{'original':True});self.assertEqual(raw.fetched_at,original_raw)
        self.assertEqual(match.updated_at,before['updated_at']);self.assertEqual(match.raw_data,before['raw_data'])
        # A fixtures-only payload cannot claim to have delivered the four
        # absent subresources. Preserve the repair gap until real empty or
        # populated arrays are observed (no phantom completion).
        remaining = repair_plan(self.cursor,[link.external_id])
        self.assertEqual(len(remaining),1)
        self.assertEqual(
            remaining[0]['missing_types'],
            ['event','lineups','players','statistics'],
        )
        # This collector intentionally ignores absent/empty statistics,
        # lineups and players in a bulk fixture packet; only genuinely
        # populated embedded resources close those three repair gaps.
        partial = dict(row,events=[],statistics=[],lineups=[],players=[])
        collector._store_detail_batch([link.external_id],dict(response=[partial]))
        self.assertEqual(
            repair_plan(self.cursor,[link.external_id])[0]['missing_types'],
            ['lineups','players','statistics'],
        )
        populated = dict(
            row,
            events=[],
            statistics=[
                {'team':{'id':10},'statistics':[{'type':'Shots on Goal','value':0}]},
                {'team':{'id':20},'statistics':[{'type':'Shots on Goal','value':1}]},
            ],
            lineups=[
                {'team':{'id':10},'startXI':[{'player':{'id':1}}]},
                {'team':{'id':20},'startXI':[{'player':{'id':2}}]},
            ],
            players=[
                {'team':{'id':10},'players':[{'player':{'id':1}}]},
                {'team':{'id':20},'players':[{'player':{'id':2}}]},
            ],
        )
        collector._store_detail_batch([link.external_id],dict(response=[populated]))
        self.assertEqual(repair_plan(self.cursor,[link.external_id]),[])
        self.cursor.refresh_from_db();self.assertEqual(self.cursor.detailed_fixtures_saved,0)

    @patch('data_collector.management.commands.repair_api_football_archive.ArchiveRepairCollector',side_effect=AssertionError('No provider client in dry run'))
    def test_repair_requires_explicit_execute(self,client):
        match,link=self.make_fixture(-72)
        with TemporaryDirectory() as d:
            p=Path(d)/'ids.json';p.write_text(json.dumps([link.external_id]));out=StringIO()
            call_command('repair_api_football_archive',fixture_ids_file=p,stdout=out)
            self.assertIn('"execute": false',out.getvalue())
        client.assert_not_called();self.assertEqual(RawMatchData.objects.count(),0)

    def test_unknown_id_and_unbounded_id_list_rejected(self):
        with self.assertRaisesRegex(ValueError,'Missing or conflicting'):repair_plan(self.cursor,['987654'])
        with self.assertRaisesRegex(ValueError,'1 and 200'):repair_plan(self.cursor,list(range(1,202)))
