"""One offline regression gate: provider hub, free quota rules and match identity.

No requests to real football APIs in any test.
"""
from datetime import timedelta
from unittest.mock import patch
from io import StringIO

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from football.models import Match, Season, Team, Tournament
from provider_data.management.commands.collect_soccer_odds_feeds import (
    SETTINGS, _parse_kickoff, _match_candidate, select_plan,
    store_provider_reply, record_transport_failure, reserve_provider_request,
)
from provider_data.management.commands.sync_full_football_sources import _pfl
from provider_data.models import (
    Provider, ProviderFetchRun, ProviderRawSnapshot, ProviderMatchLink,
)


class SoccerOddsRawTests(TestCase):
    def setUp(self):
        self.now = timezone.now()
        tournament = Tournament.objects.create(name="Full provider hub")
        season = Season.objects.create(tournament=tournament, name="2026")
        home = Team.objects.create(name="Highbury Utd")
        away = Team.objects.create(name="Eastbury City")
        self.match = Match.objects.create(
            home_team=home, away_team=away,
            tournament=tournament, season=season,
            start_timestamp=self.now + timedelta(hours=4),
            status="scheduled",
        )
        self.row = {
            "id": "abc-999",
            "sport_key": "soccer_epl",
            "commence_time": self.match.start_timestamp.isoformat(),
            "home_team": home.name, "away_team": away.name,
            "bookmakers": [{
                "key": "pinnacle", "markets": [
                    {"key": "h2h", "outcomes": [
                        {"name": home.name, "price": 2.2},
                        {"name": "Draw", "price": 3.4},
                        {"name": away.name, "price": 3.1},
                    ]}
                ],
            }],
            "future_schema_field": {"unexpected": ["preserved"]},
        }

    def test_default_preview_never_calls_provider(self):
        with patch.dict("os.environ", {}, clear=True):
            for slug in SETTINGS:
                status, sport = select_plan(slug)
                self.assertEqual(status, "KEY_MISSING")
            with patch(
                "provider_data.management.commands.collect_soccer_odds_feeds.urlopen"
            ) as http:
                stream = StringIO()
                call_command("collect_soccer_odds_feeds", stdout=stream)
                http.assert_not_called()
                self.assertIn("KEY_MISSING", stream.getvalue())

    def test_api_key_enables_collection_without_second_toggle(self):
        with patch.dict("os.environ", {"MAGICSCORE_PROPLINE_API_KEY": "dummy"},
                        clear=True):
            self.assertEqual(select_plan("propline", self.now),
                             ("DUE", "soccer_epl"))
        with patch.dict("os.environ", {
            "MAGICSCORE_PROPLINE_API_KEY": "dummy",
            "MAGICSCORE_PROPLINE_ENABLED": "0",
        }, clear=True):
            self.assertEqual(select_plan("propline", self.now)[0],
                             "PERMISSION_DISABLED")

    def test_the_odds_api_monthly_credits_and_four_hour_global_pacing(self):
        with patch.dict("os.environ", {
            "MAGICSCORE_THE_ODDS_API_KEY": "dummy",
        }, clear=True):
            self.assertEqual(select_plan("the_odds_api", self.now),
                             ("DUE", "soccer_epl"))
            p = Provider.objects.create(
                slug="the_odds_api", name="Odds API", is_enabled=True
            )
            ProviderFetchRun.objects.create(
                provider=p, capability="odds", scope_key="odds:soccer_epl",
                request_count=1, started_at=self.now,
            )
            self.assertEqual(
                select_plan("the_odds_api", self.now + timedelta(hours=1))[0],
                "COOLDOWN",
            )
            self.assertEqual(
                select_plan("the_odds_api", self.now + timedelta(hours=4, minutes=1)),
                ("DUE", "soccer_spain_la_liga"),
            )
            ProviderFetchRun.objects.create(
                provider=p, capability="odds", scope_key="odds:history",
                request_count=190, started_at=self.now - timedelta(days=8),
            )
            self.assertEqual(
                select_plan("the_odds_api", self.now + timedelta(hours=5))[0],
                "LOCAL_QUOTA_CAP",
            )

    def test_propline_rotates_leagues_without_double_polls(self):
        with patch.dict("os.environ", {
            "MAGICSCORE_PROPLINE_API_KEY": "dummy",
        }, clear=True):
            p = Provider.objects.create(
                slug="propline", name="PropLine", is_enabled=True
            )
            ProviderFetchRun.objects.create(
                provider=p, capability="odds", scope_key="odds:soccer_epl",
                request_count=1, started_at=self.now,
            )
            self.assertEqual(
                select_plan("propline", self.now + timedelta(minutes=12))[0],
                "COOLDOWN",
            )
            self.assertEqual(
                select_plan("propline", self.now + timedelta(minutes=32)),
                ("DUE", "soccer_spain_la_liga"),
            )

    def test_full_json_immutable_and_exact_candidate_not_auto_verified(self):
        snapshot = store_provider_reply(
            "propline", "soccer_epl", [self.row],
            200, {"X-Daily-Remaining": "991"}, self.now,
        )
        p = Provider.objects.get(slug="propline")
        raw = ProviderRawSnapshot.objects.get(pk=snapshot["snapshot_id"])
        self.assertEqual(raw.payload[0]["future_schema_field"],
                         {"unexpected": ["preserved"]})
        self.assertEqual(raw.payload[0]["bookmakers"][0]["key"], "pinnacle")
        self.assertEqual(raw.capability, "odds")
        self.assertEqual(snapshot["match_candidates"], 1)
        link = ProviderMatchLink.objects.get(provider=p)
        self.assertEqual(link.match_id, self.match.id)
        self.assertTrue(link.is_safe)
        self.assertFalse(link.is_verified)
        self.assertEqual(link.evidence["auto_promoted"], False)
        self.assertFalse(raw.metadata["model_eligible"])

    def test_ambiguous_and_reversed_names_not_linked(self):
        other = Team.objects.create(name="Reverse Club")
        t = Tournament.objects.first()
        s = Season.objects.first()
        home = Team.objects.get(name="Highbury Utd")
        Match.objects.create(
            home_team=home, away_team=Team.objects.get(name="Eastbury City"),
            tournament=t, season=s,
            start_timestamp=self.match.start_timestamp,
            status="scheduled",
        )
        self.assertIsNone(_match_candidate(self.row))
        reversed_row = dict(self.row, home_team="Eastbury City",
                            away_team="Highbury Utd")
        self.assertIsNone(_match_candidate(reversed_row))

    def test_run_ledger_hard_limits_and_cooldown(self):
        with patch.dict("os.environ", {
            "MAGICSCORE_PROPLINE_ENABLED": "1",
            "MAGICSCORE_PROPLINE_API_KEY": "test-only",
        }):
            state, sport = select_plan("propline", self.now)
            self.assertEqual((state, sport), ("DUE", "soccer_epl"))
            self.assertEqual(
                store_provider_reply(
                    "propline", "soccer_epl", [self.row],
                    200, {"X-Daily-Remaining": "800"}, self.now,
                )["http"], 1
            )
            self.assertEqual(select_plan("propline", self.now)[0], "COOLDOWN")
            p = Provider.objects.get(slug="propline")
            ProviderFetchRun.objects.create(
                provider=p, capability="odds", scope_key="odds:other",
                request_count=899, started_at=self.now,
            )
            self.assertEqual(
                select_plan("propline", self.now)[0],
                "LOCAL_QUOTA_CAP",
            )

    def test_pre_http_reservation_prevents_racing_monthly_calls(self):
        with patch.dict("os.environ", {
            "MAGICSCORE_THE_ODDS_API_KEY": "test-only",
        }, clear=True):
            state, sport, reservation = reserve_provider_request("the_odds_api")
            self.assertEqual((state, sport), ("RESERVED", "soccer_epl"))
            self.assertIsNotNone(reservation)
            self.assertEqual(select_plan("the_odds_api")[0], "COOLDOWN")
            run = ProviderFetchRun.objects.get(pk=reservation)
            self.assertEqual(run.metadata["credits_charged"], 2)
            record_transport_failure("the_odds_api", sport, "network",
                                     reservation_id=reservation)
            run.refresh_from_db()
            self.assertEqual(run.status, "failed")
            self.assertEqual(run.request_count, 1)
            self.assertEqual(run.metadata["credits_charged"], 2)
            self.assertEqual(ProviderFetchRun.objects.filter(
                provider__slug="the_odds_api").count(), 1)

    def test_pre_http_reservation_prevents_racing_prop_calls(self):
        with patch.dict("os.environ", {
            "MAGICSCORE_PROPLINE_API_KEY": "test-only",
        }, clear=True):
            state, sport, reservation = reserve_provider_request("propline")
            self.assertEqual((state, sport), ("RESERVED", "soccer_epl"))
            self.assertIsNotNone(reservation)
            self.assertEqual(select_plan("propline")[0], "COOLDOWN")
            result = store_provider_reply(
                "propline", sport, [self.row], 200,
                {"X-Daily-Remaining": "850"},
                reservation_id=reservation,
            )
            self.assertEqual(result["http"], 1)
            self.assertEqual(
                ProviderFetchRun.objects.filter(provider__slug="propline").count(), 1,
            )

    def test_failed_transport_is_debited_without_credentials(self):
        record_transport_failure("the_odds_api", "soccer_epl", "network")
        run = ProviderFetchRun.objects.get(provider__slug="the_odds_api")
        self.assertEqual(run.request_count, 1)
        self.assertEqual(run.error_count, 1)
        self.assertEqual(run.metadata["failure_type"], "network")
        self.assertNotIn("apiKey", str(run.scope))

    def test_odds_provider_balance_is_saved_without_key(self):
        store_provider_reply(
            "the_odds_api", "soccer_epl", [self.row], 200,
            {"X-Requests-Remaining": "300",
             "X-Requests-Last": "2",
             "authorization": "SECRET_SHOULD_NOT_BE_STORED"}, self.now
        )
        snap = ProviderRawSnapshot.objects.get(provider__slug="the_odds_api")
        self.assertEqual(snap.response_headers["x-requests-remaining"], "300")
        self.assertNotIn("authorization", snap.response_headers)

    def test_pfl_official_staging_gate_and_cooldown(self):
        self.assertEqual(_pfl(self.now, apply=False), "UNREGISTERED")
        p = Provider.objects.create(
            slug="pfl_official", name="PFL", is_enabled=False,
        )
        self.assertEqual(_pfl(self.now, apply=False), "DUE_6_ENDPOINTS")
        ProviderFetchRun.objects.create(
            provider=p, capability="fixtures",
            scope_key="pfl_official:fixtures",
            request_count=3, started_at=self.now,
        )
        self.assertEqual(_pfl(self.now, apply=False), "COOLDOWN")
        p.is_enabled = True
        p.save(update_fields=["is_enabled"])
        self.assertEqual(_pfl(self.now, apply=False),
                         "COLLECTOR_ADMISSION_MISMATCH")

    def test_offline_only_apply_never_calls_http_collectors(self):
        from provider_data.management.commands import sync_full_football_sources as hub
        out = StringIO()
        with patch.object(hub, "_normalized", return_value={
            "goal_jleague": {"result": "executed"},
        }) as offline:
            with patch.object(hub, "_run_command", return_value={
                "result": "executed",
            }) as action:
                call_command(
                    "sync_full_football_sources",
                    apply=True, offline_only=True, stdout=out,
                )
        offline.assert_called_once_with(apply=True)
        action.assert_called_once_with(
            "project_bsd_stored_rosters", apply=True, limit=100,
        )
        self.assertIn("HTTP=0", out.getvalue())

    def test_nonodds_cycle_never_polls_free_odds_or_repeats_offline_work(self):
        from provider_data.management.commands import sync_full_football_sources as hub
        with patch.object(hub, "_normalized") as offline:
            with patch.object(hub, "_run_command", return_value={
                "result": "executed",
            }) as action:
                call_command(
                    "sync_full_football_sources",
                    apply=True, collect_only=True, skip_free_odds=True,
                    stdout=StringIO(),
                )
        called = [item.args[0] for item in action.call_args_list]
        self.assertIn("collect_api_football_team_squads", called)
        self.assertIn("collect_source_raw_gaps", called)
        self.assertNotIn("collect_soccer_odds_feeds", called)
        self.assertNotIn("collect_propline_extended", called)
        self.assertNotIn("project_bsd_stored_rosters", called)
        offline.assert_not_called()

    def test_offline_only_failure_returns_nonzero(self):
        from django.core.management.base import CommandError
        from provider_data.management.commands import sync_full_football_sources as hub
        with patch.object(hub, "_normalized", return_value={
            "goal_jleague": {"result": "failed", "type": "ValueError"},
        }):
            with patch.object(hub, "_run_command", return_value={
                "result": "executed",
            }):
                with self.assertRaises(CommandError):
                    call_command(
                        "sync_full_football_sources",
                        apply=True, offline_only=True, stdout=StringIO(),
                    )

    def test_full_hub_preview_no_network(self):
        with patch.dict("os.environ", {}, clear=True):
            with patch("provider_data.management.commands.collect_soccer_odds_feeds.urlopen") as odds:
                out = StringIO()
                call_command("sync_full_football_sources", stdout=out)
                odds.assert_not_called()
                report = out.getvalue()
                for name in ("api_football", "bsd_football",
                             "beton_altenar", "goal_api", "promiedos",
                             "jleague_official", "pfl_official",
                             "the_odds_api", "propline"):
                    self.assertIn("FULL SOURCE: " + name, report)
