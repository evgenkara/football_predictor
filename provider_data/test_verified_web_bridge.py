"""One zero-HTTP gate: stored verified BSD squad -> Team -> Product Sync -> web,
plus actual post-match player ratings shipped to the public Match Center.
"""
from datetime import timedelta
from unittest.mock import patch

from django.contrib.contenttypes.models import ContentType
from django.test import TestCase
from django.utils import timezone

from football.models import (
    Match, RawMatchData, Season, Team, Tournament, ExternalTeamId,
)
from provider_data.models import (
    Provider, ProviderEntityLink, ProviderRawSnapshot, ProviderMatchLink,
)
from provider_data.services.bsd_team_identity_bridge import (
    recover_saved_squad_identities,
)
from provider_data.management.commands.project_bsd_stored_rosters import (
    project_saved_rosters,
)
from predictions.services.product_sync import (
    _import_public_rosters, build_product_payload,
)
from web.services.team_center import _build_team_squad
from web.services.match_center import _verified_match_player_ratings


class VerifiedRawWebBridgeTests(TestCase):
    def setUp(self):
        self.now=timezone.now()
        self.provider=Provider.objects.create(
            slug="bsd_football",name="BSD",is_enabled=True,
        )
        self.league=Tournament.objects.create(name="Bridge Test")
        self.season=Season.objects.create(tournament=self.league,name="2026")
        self.home=Team.objects.create(name="Bridge Home",raw_data={"private":"preserve-me"})
        self.away=Team.objects.create(name="Bridge Away")
        self.match=Match.objects.create(
            tournament=self.league,season=self.season,
            home_team=self.home,away_team=self.away,
            start_timestamp=self.now-timedelta(minutes=20),
            status="finished",home_score=2,away_score=0,
        )
        ExternalTeamId.objects.create(
            provider="api_football",team=self.home,external_id="101"
        )
        ExternalTeamId.objects.create(
            provider="api_football",team=self.away,external_id="102"
        )
        self.link=ProviderEntityLink.objects.create(
            provider=self.provider,entity_type="team",
            external_id="391",external_name=self.home.name,
            decision="accepted",is_verified=True,
            canonical_content_type=ContentType.objects.get_for_model(Team),
            canonical_object_id=self.home.id,
        )
        self.players=[
            {"id":300+i,"name":f"Known Player {i}","number":i,
             "position":"D","availability":"injured" if i==2 else "available"}
            for i in range(20)
        ]

    def save_squad_raw(self,rows):
        return ProviderRawSnapshot.objects.create(
            provider=self.provider,capability="player_identity",
            semantic_status="success",
            collector_version="bsd_auxiliary_roster_form_v1",
            request_key="bsd:aux:squad:391",external_team_id="391",
            endpoint="/teams/391/squad/",fetched_at=self.now,
            payload={"players":rows},
        )

    def test_confirmed_squad_reaches_optional_v5_product_section(self):
        self.save_squad_raw(self.players)
        projected=project_saved_rosters(apply=True)
        self.assertEqual(projected["http"],0)
        self.assertEqual(projected["saved"],1)
        self.assertEqual(projected["players"],20)
        self.home.refresh_from_db()
        self.assertEqual(len(_build_team_squad(self.home,None)),20)
        payload=build_product_payload(now=self.now)
        section=payload["sections"]["web.TeamRoster"]
        self.assertEqual(section["fields"],[
            "team_id","captured_at","provider","external_team_id","players"
        ])
        self.assertEqual(len(section["rows"]),1)
        self.assertNotIn("private",str(section["rows"]))
        self.assertNotIn("raw_data",payload["sections"]["football.Team"]["fields"])
        # Simulate target VPS: it already has a Team row but no roster.
        self.home.raw_data={"other_source":{"value":"untouched"}}
        self.home.save(update_fields=["raw_data"])
        received=_import_public_rosters(section)
        self.assertEqual(received["updated"],1)
        self.home.refresh_from_db()
        self.assertEqual(self.home.raw_data["other_source"]["value"],"untouched")
        self.assertEqual(len(_build_team_squad(self.home,None)),20)
        self.assertEqual(_import_public_rosters(section)["unchanged"],1)

    def test_incomplete_squad_never_claimed_full_or_sent_to_vps(self):
        self.save_squad_raw(self.players[:8])
        report=project_saved_rosters(apply=True)
        self.assertEqual(report["incomplete"],1)
        self.assertNotIn("saved",report)
        self.assertEqual(
            build_product_payload(now=self.now)["sections"]["web.TeamRoster"]["rows"],
            [],
        )

    def test_unknown_identity_is_kept_raw_only(self):
        self.link.is_verified=False
        self.link.save(update_fields=["is_verified"])
        self.save_squad_raw(self.players)
        report=project_saved_rosters(apply=True)
        self.assertEqual(report["unverified"],1)
        self.assertEqual(report["http"],0)
        self.home.refresh_from_db()
        self.assertNotIn("bsd_current_squad",self.home.raw_data)

    def test_native_player_ratings_visible_only_after_finish_and_exported(self):
        RawMatchData.objects.create(
            match=self.match,provider="api_football",
            data_type=RawMatchData.DataType.PLAYERS,
            data={"response":[
                {"team":{"id":101},"players":[{
                    "player":{"id":700,"name":"Real Rated Player"},
                    "statistics":[{"games":{"rating":"8.4","position":"F"}}],
                }]},
                {"team":{"id":102},"players":[{
                    "player":{"id":701,"name":"Away Rated Player"},
                    "statistics":[{"games":{"rating":"7.3","position":"D"}}],
                }]},
            ]},
        )
        ratings=_verified_match_player_ratings(self.match)
        self.assertEqual(ratings["home"][0]["rating"],8.4)
        self.assertEqual(ratings["away"][0]["rating"],7.3)
        rows=build_product_payload(now=self.now)["sections"]["football.RawMatchData"]["rows"]
        self.assertTrue(any(r["data_type"]=="players" for r in rows))
        self.match.status="scheduled"
        self.match.save(update_fields=["status"])
        self.assertEqual(_verified_match_player_ratings(self.match),{"home":[],"away":[]})

    def _add_proven_fixture(self, date, external_match_id):
        match=Match.objects.create(
            tournament=self.league,season=self.season,
            home_team=self.home,away_team=self.away,
            start_timestamp=date,status="finished",
            home_score=2,away_score=0,
        )
        ProviderMatchLink.objects.create(
            provider=self.provider,match=match,
            external_match_id=external_match_id,
            external_home_team_id="391",
            external_away_team_id="392",
            external_home_name=self.home.name,
            external_away_name=self.away.name,
            source_kickoff=match.start_timestamp,
            is_safe=True,is_verified=True,
        )
        return match

    def test_two_verified_fixtures_recover_team_identity_for_saved_squad(self):
        self.link.delete()
        self.save_squad_raw(self.players)
        self._add_proven_fixture(self.now-timedelta(days=1),"bsd-evt-1")
        self._add_proven_fixture(self.now-timedelta(days=7),"bsd-evt-2")
        result=project_saved_rosters(apply=True)
        self.assertEqual(result["identity.linked"],1)
        self.assertEqual(result["saved"],1)
        self.assertEqual(result["http"],0)
        self.assertTrue(ProviderEntityLink.objects.filter(
            provider=self.provider,entity_type="team",external_id="391",
            is_verified=True,canonical_object_id=self.home.pk
        ).exists())
        self.home.refresh_from_db()
        self.assertEqual(len(_build_team_squad(self.home,None)),20)

    def test_single_fixture_is_not_sufficient_to_promote_team_identity(self):
        self.link.delete()
        self.save_squad_raw(self.players)
        self._add_proven_fixture(self.now-timedelta(days=1),"bsd-evt-1")
        result=project_saved_rosters(apply=True)
        self.assertEqual(result["identity.insufficient_proof"],1)
        self.assertEqual(result["unverified"],1)
        self.assertEqual(result["http"],0)

    def test_two_conflicting_fixtures_never_promote_team_identity(self):
        self.link.delete()
        self.save_squad_raw(self.players)
        self._add_proven_fixture(self.now-timedelta(days=1),"bsd-evt-1")
        self._add_proven_fixture(self.now-timedelta(days=7),"bsd-evt-2")
        new_team=Team.objects.create(name="Different Home")
        different=Match.objects.create(
            tournament=self.league,season=self.season,
            home_team=new_team,away_team=self.away,
            start_timestamp=self.now-timedelta(days=9),
            status="finished",home_score=1,away_score=0,
        )
        ProviderMatchLink.objects.create(
            provider=self.provider,match=different,
            external_match_id="bsd-evt-3",
            external_home_team_id="391",
            external_away_team_id="392",
            external_home_name=new_team.name,
            external_away_name=self.away.name,
            source_kickoff=different.start_timestamp,
            is_safe=True,is_verified=True,
        )
        result=recover_saved_squad_identities(apply=True)
        self.assertEqual(result["no_unique_identity"],1)
        self.assertFalse(ProviderEntityLink.objects.filter(
            provider=self.provider,entity_type="team",external_id="391",
            is_verified=True
        ).exists())

    def test_eight_player_squad_uses_stored_independent_player_list(self):
        self.save_squad_raw(self.players[:8])
        from provider_data.management.commands.collect_bsd_auxiliary import choose_due
        task=choose_due(self.provider,self.now)
        self.assertEqual(task["kind"],"players")
        self.assertEqual(task["path"],"/players/")
        self.assertEqual(task["params"]["team_id"],391)
        ProviderRawSnapshot.objects.create(
            provider=self.provider,capability="player_identity",
            semantic_status="success",
            collector_version="bsd_auxiliary_roster_form_v1",
            request_key="bsd:aux:players:391",external_team_id="391",
            endpoint="/players/",fetched_at=self.now+timedelta(seconds=1),
            payload={"count":20,"results":self.players},
        )
        result=project_saved_rosters(apply=True)
        self.assertEqual(result["saved"],1)
        self.assertEqual(result["players"],20)
        self.assertEqual(result["http"],0)
        self.home.refresh_from_db()
        self.assertEqual(len(_build_team_squad(self.home,None)),20)
