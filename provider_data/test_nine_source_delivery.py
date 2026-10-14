"""Integrated offline gate for nine-provider delivery, odds, product and Model Arena."""
from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone

from football.models import Team, Tournament, Season, Match, ExternalTeamId
from predictions.models import CanonicalOddsQuote
from predictions.services.product_sync import (
    _public_roster_rows, _import_public_rosters,
)
from predictions.services.causal_multisource_training import build_training_rows
from provider_data.models import (
    Provider, ProviderMatchLink, ProviderRawSnapshot,
)
from provider_data.management.commands.collect_soccer_odds_feeds import (
    SETTINGS, select_plan,
)
from provider_data.management.commands.collect_propline_extended import (
    collect_cycle,
)
from provider_data.management.commands.verify_free_soccer_odds_identity import (
    verify,
)
from provider_data.management.commands.materialize_free_soccer_odds import (
    run_once, market_quotes, verified_match,
)
from web.services.team_center import (
    _official_registered_squad, _finished_team_form,
)


class NineSourceDeliveryTests(TestCase):
    def setUp(self):
        self.now=timezone.now().replace(microsecond=0)
        self.league=Tournament.objects.create(name="Quality League")
        self.season=Season.objects.create(tournament=self.league,name="2026")
        self.home=Team.objects.create(name="Alpha United")
        self.away=Team.objects.create(name="Beta City")
        self.match=Match.objects.create(
            tournament=self.league,season=self.season,
            home_team=self.home,away_team=self.away,
            status="scheduled",start_timestamp=self.now+timedelta(hours=4),
        )
        self.propline=Provider.objects.create(
            slug="propline",name="PropLine",is_enabled=True,
        )
        self.odds=Provider.objects.create(
            slug="the_odds_api",name="The Odds API",is_enabled=True,
        )

    def sample_odds(self):
        return [{
            "id":"9988","commence_time":self.match.start_timestamp.isoformat(),
            "home_team":self.home.name,"away_team":self.away.name,
            "bookmakers":[{
                "key":"pinnacle",
                "markets":[
                    {"key":"h2h","outcomes":[
                        {"name":self.home.name,"price":2.1},
                        {"name":"Draw","price":3.4},
                        {"name":self.away.name,"price":3.7},
                    ]},
                    {"key":"totals","team":None,"outcomes":[
                        {"name":"Over","price":1.91,"point":2.5},
                        {"name":"Under","price":1.93,"point":2.5},
                    ]},
                    {"key":"both_teams_to_score","outcomes":[
                        {"name":"Yes","price":1.82},
                        {"name":"No","price":2.02},
                    ]},
                    {"key":"totals","team":self.home.name,"outcomes":[
                        {"name":"Over","price":1.5,"point":1.5},
                        {"name":"Under","price":2.5,"point":1.5},
                    ]},
                ],
            }],
        }]

    def link(self,provider):
        return ProviderMatchLink.objects.create(
            provider=provider,match=self.match,external_match_id="9988",
            source_kickoff=self.match.start_timestamp,is_safe=True,
            is_verified=False,
            external_home_name=self.home.name,
            external_away_name=self.away.name,
            evidence={"method":"exact_names_time_120s","auto_promoted":False},
        )

    def test_balanced_quotas_and_zero_network_preview(self):
        self.assertEqual(SETTINGS["propline"]["limit"],900)
        self.assertEqual(SETTINGS["the_odds_api"]["cost_ceiling"],2)
        with patch("provider_data.management.commands.collect_propline_extended.urlopen") as net:
            with patch.dict("os.environ",{
                "MAGICSCORE_PROPLINE_API_KEY":"test",
                "MAGICSCORE_PROPLINE_SPORTS":"soccer_epl",
            }):
                result=collect_cycle(apply=False)
            self.assertEqual(result["http"],0)
            net.assert_not_called()

    def test_verified_free_odds_to_shadow_with_complete_markets(self):
        self.link(self.propline)
        self.link(self.odds)
        confirmed=verify(apply=True)
        self.assertEqual(confirmed["verified_links"],2)
        ProviderRawSnapshot.objects.create(
            provider=self.propline,capability="odds",semantic_status="success",
            fetched_at=self.now,payload=self.sample_odds(),
            collector_version="propline_football_extended_v1",
        )
        out=run_once(apply=True)
        self.assertEqual(out["http"],0)
        self.assertEqual(out["quotes_inserted"],7)
        q=CanonicalOddsQuote.objects.filter(provider="propline")
        self.assertEqual(q.count(),7)
        self.assertTrue(all(
            r.source_provenance["model_eligible"] is False for r in q
        ))
        replay=run_once(apply=True)
        self.assertEqual(replay.get("quotes_inserted",0),0)

    def test_generic_verified_flag_is_not_independent_source_proof(self):
        link = self.link(self.propline)
        link.is_verified = True
        link.save(update_fields=["is_verified"])
        self.assertIsNone(verified_match(self.propline.id, self.sample_odds()[0]))

    def test_unresolved_raw_queue_rotates_without_repeated_http(self):
        from provider_data.models import ProviderSnapshotProcessing

        self.link(self.propline)
        for ago in (2, 1):
            ProviderRawSnapshot.objects.create(
                provider=self.propline, capability="odds",
                semantic_status="success",
                fetched_at=self.now - timedelta(minutes=ago),
                payload=self.sample_odds(),
            )
        first = run_once(apply=True, limit=1)
        self.assertEqual(first["snapshots"], 1)
        self.assertEqual(first["pending_snapshots"], 1)
        second = run_once(apply=True, limit=1)
        self.assertEqual(second["snapshots"], 1)
        self.assertEqual(second["pending_snapshots"], 1)
        self.assertEqual(
            ProviderSnapshotProcessing.objects.filter(
                metadata__free_soccer_odds_pending_events_v2=1,
            ).count(), 2,
        )
        self.assertEqual(
            CanonicalOddsQuote.objects.filter(provider="propline").count(), 0,
        )

    def test_partial_raw_replay_adds_later_verified_event_without_duplicates(self):
        # One immutable league RAW snapshot can contain 100+ native events.
        # Confirming the first must not discard a second event forever.
        from provider_data.models import ProviderSnapshotProcessing

        self.link(self.propline)
        self.link(self.odds)
        self.assertEqual(verify(apply=True)["verified_links"], 2)

        home2 = Team.objects.create(name="Gamma FC")
        away2 = Team.objects.create(name="Delta Town")
        match2 = Match.objects.create(
            tournament=self.league, season=self.season,
            home_team=home2, away_team=away2,
            status="scheduled",
            start_timestamp=self.now + timedelta(hours=6),
        )
        row2 = dict(self.sample_odds()[0])
        row2.update({
            "id": "9989", "home_team": home2.name,
            "away_team": away2.name,
            "commence_time": match2.start_timestamp.isoformat(),
            "bookmakers": [{
                "key": "pinnacle", "markets": [{
                    "key": "h2h", "outcomes": [
                        {"name": home2.name, "price": 2.0},
                        {"name": "Draw", "price": 3.3},
                        {"name": away2.name, "price": 3.9},
                    ],
                }],
            }],
        })
        ProviderMatchLink.objects.create(
            provider=self.propline, match=match2,
            external_match_id="9989",
            source_kickoff=match2.start_timestamp,
            external_home_name=home2.name,
            external_away_name=away2.name,
            is_safe=True, is_verified=False,
            evidence={"method": "exact_names_time_120s"},
        )
        snap = ProviderRawSnapshot.objects.create(
            provider=self.propline, capability="odds",
            semantic_status="success", fetched_at=self.now,
            payload=[self.sample_odds()[0], row2],
        )
        first = run_once(apply=True)
        self.assertEqual(first["quotes_inserted"], 7)
        self.assertEqual(first["pending_snapshots"], 1)
        progress = ProviderSnapshotProcessing.objects.get(snapshot=snap)
        self.assertNotEqual(
            progress.metadata.get("free_soccer_odds_version"),
            "free_soccer_odds_v2",
        )

        ProviderMatchLink.objects.create(
            provider=self.odds, match=match2,
            external_match_id="9989",
            source_kickoff=match2.start_timestamp,
            external_home_name=home2.name,
            external_away_name=away2.name,
            is_safe=True, is_verified=False,
            evidence={"method": "exact_names_time_120s"},
        )
        self.assertEqual(verify(apply=True)["verified_links"], 2)
        second = run_once(apply=True)
        self.assertEqual(second["quotes_inserted"], 3)
        self.assertEqual(second["fully_processed"], 1)
        self.assertEqual(
            CanonicalOddsQuote.objects.filter(provider="propline").count(), 10,
        )
        third = run_once(apply=True)
        self.assertEqual(third.get("quotes_inserted", 0), 0)

    def test_single_provider_never_auto_verifies_or_produces_odds(self):
        self.link(self.propline)
        self.assertEqual(verify(apply=True).get("verified_links", 0), 0)
        ProviderRawSnapshot.objects.create(
            provider=self.propline, capability="odds",
            semantic_status="success", fetched_at=self.now,
            payload=self.sample_odds(),
        )
        self.assertEqual(run_once(apply=True).get("quotes_inserted", 0), 0)
        self.assertFalse(self.propline.match_links.get().is_verified)

    def test_wrong_identity_or_late_capture_never_generates_shadow(self):
        self.link(self.odds)
        row=self.sample_odds()[0]
        reversed_row={**row,"home_team":self.away.name,
                      "away_team":self.home.name}
        self.assertIsNone(verified_match(self.odds.id,reversed_row))
        all_quotes=list(market_quotes(
            reversed_row,match=self.match,provider="the_odds_api",
            captured_at=self.now,snapshot_id=100
        ))
        # The materializer validates identity first; the parser alone is pure.
        self.assertEqual(len(all_quotes),7)
        ProviderRawSnapshot.objects.create(
            provider=self.odds,capability="odds",semantic_status="success",
            fetched_at=self.match.start_timestamp+timedelta(minutes=2),
            payload=self.sample_odds(),
        )
        self.assertEqual(run_once(apply=True).get("quotes_inserted",0),0)

    def test_official_api_squad_survives_product_transfer(self):
        ExternalTeamId.objects.create(
            provider="api_football",team=self.home,external_id="998"
        )
        squad=[{"id":100+i,"name":f"Footballer {i}",
                "number":i,"position":"Defender","age":24}
               for i in range(20)]
        self.home.raw_data={"private_value":"dont-transfer",
                            "api_football_current_squad":{
                                "team_api_id":998,
                                "captured_at":self.now.isoformat(),
                                "players":squad}}
        self.home.save(update_fields=["raw_data"])
        self.assertEqual(len(_official_registered_squad(self.home)),20)
        from football.models import Match
        payload=_public_roster_rows(Match.objects.filter(pk=self.match.pk))
        self.assertEqual(len(payload),1)
        self.assertEqual(payload[0]["provider"],"api_football")
        self.assertNotIn("private_value",str(payload))
        self.home.raw_data={"keep":"existing"}
        self.home.save(update_fields=["raw_data"])
        section={"fields":["team_id","captured_at","provider",
                           "external_team_id","players"],"rows":payload}
        self.assertEqual(_import_public_rosters(section)["updated"],1)
        self.home.refresh_from_db()
        self.assertEqual(self.home.raw_data["keep"],"existing")
        self.assertEqual(len(_official_registered_squad(self.home)),20)

    def test_match_form_home_away_monthly_from_real_results(self):
        Match.objects.create(
            tournament=self.league,season=self.season,
            home_team=self.home,away_team=self.away,
            start_timestamp=self.now-timedelta(days=5),status="finished",
            home_score=3,away_score=1,
        )
        Match.objects.create(
            tournament=self.league,season=self.season,
            home_team=self.away,away_team=self.home,
            start_timestamp=self.now-timedelta(days=7),status="finished",
            home_score=1,away_score=1,
        )
        data=_finished_team_form(self.home,now=self.now)
        self.assertEqual(data["overall"]["played"],2)
        self.assertEqual(data["home"]["wins"],1)
        self.assertEqual(data["away"]["draws"],1)
        self.assertEqual(data["overall"]["gf"],4)
        self.assertTrue(data["months"])

    def test_train_rows_exclude_late_backfilled_results(self):
        prior=Match.objects.create(
            tournament=self.league,season=self.season,
            home_team=self.home,away_team=self.away,
            start_timestamp=self.now-timedelta(days=30),
            status="finished",home_score=2,away_score=1,
        )
        Match.objects.filter(pk=prior.pk).update(
            updated_at=self.now-timedelta(days=29)
        )
        target=Match.objects.create(
            tournament=self.league,season=self.season,
            home_team=self.home,away_team=self.away,
            start_timestamp=self.now-timedelta(days=2),
            status="finished",home_score=1,away_score=1,
        )
        rows=build_training_rows(now=self.now,limit=10)
        ours=next(r for r in rows if r["match_id"]==target.pk)
        self.assertEqual(ours["features"]["home_all"]["n"],1)
        self.assertEqual(ours["features"]["home_all"]["gf"],2.0)
        self.assertFalse(ours["training_allowed"])
        Match.objects.filter(pk=prior.pk).update(
            updated_at=self.now
        )
        rows=build_training_rows(now=self.now,limit=10)
        ours=next(r for r in rows if r["match_id"]==target.pk)
        self.assertEqual(ours["features"]["home_all"]["n"],0)
