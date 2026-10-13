"""Independent BSD roster/form/transfer missing-first regression, offline only."""
from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.contrib.contenttypes.models import ContentType
from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from football.models import Team
from provider_data.models import (
    Provider, ProviderEntityLink, ProviderFetchRun, ProviderRawSnapshot,
)
from provider_data.management.commands.collect_bsd_auxiliary import (
    squad_from_response, _verified_team, _quota_state, choose_due, run_once,
)
from web.services.team_center import _build_team_squad


class BsdAuxiliaryTests(TestCase):
    def setUp(self):
        self.now = timezone.now()
        self.provider=Provider.objects.create(
            slug="bsd_football",name="BSD",is_enabled=True
        )
        self.team=Team.objects.create(name="Northwind")
        self.native_id="391"
        self.link=ProviderEntityLink.objects.create(
            provider=self.provider,entity_type="team",
            external_id=self.native_id,external_name=self.team.name,
            is_verified=True,decision="accepted",
            canonical_content_type=ContentType.objects.get_for_model(Team),
            canonical_object_id=self.team.pk,
        )
        self.players=[
            {"id":1200+i,"name":f"Athlete {i}","number":i,
             "position":"D","availability":"injured" if i==3 else "available"}
            for i in range(20)
        ]

    def test_full_club_roster_from_bsd_with_availability(self):
        squad=squad_from_response(
            {"players":self.players},team_external_id=self.native_id,
            captured_at=self.now
        )
        self.assertEqual(squad["count"],20)
        self.assertEqual(squad["players"][3]["availability"],"injured")
        self.assertTrue(squad["identity_verified"])
        self.assertEqual(_verified_team(self.provider,self.native_id),self.team.pk)
        raw=dict(self.team.raw_data or {})
        raw["bsd_current_squad"]=squad
        self.team.raw_data=raw
        self.team.save(update_fields=["raw_data"])
        shown=_build_team_squad(self.team,None)
        self.assertEqual(len(shown),20)
        self.assertEqual(shown[3]["availability"],"injured")

    def test_unverified_identity_is_not_projected(self):
        self.link.is_verified=False
        self.link.decision="unresolved"
        self.link.save(update_fields=["is_verified","decision"])
        self.assertIsNone(_verified_team(self.provider,self.native_id))
        self.assertEqual(_build_team_squad(self.team,None),[])

    def test_due_selection_and_deduplication(self):
        task=choose_due(self.provider,self.now)
        self.assertIsNotNone(task)
        self.assertEqual(task["kind"],"squad")
        self.assertEqual(task["path"],"/teams/391/squad/")
        self.assertEqual(task["scope"],"bsd:aux:squad:391")
        ProviderFetchRun.objects.create(
            provider=self.provider,scope_key=task["scope"],
            capability="player_identity",status="success",
            started_at=self.now,request_count=1,
        )
        newer=choose_due(self.provider,self.now)
        self.assertNotEqual(newer["scope"],task["scope"])

    def test_existing_shared_quota_and_rate_limit_are_honored(self):
        self.assertEqual(_quota_state(self.provider,self.now),"READY")
        ProviderRawSnapshot.objects.create(
            provider=self.provider,capability="player_identity",
            http_status=429,semantic_status="rate_limited",
            fetched_at=self.now,payload={},
        )
        self.assertEqual(_quota_state(self.provider,self.now),
                         "PROVIDER_COOLDOWN_429")

    def test_preview_zero_http(self):
        with patch(
            "provider_data.management.commands.collect_bsd_auxiliary.BSDClient"
        ) as network:
            out=StringIO()
            call_command("collect_bsd_auxiliary",stdout=out)
            network.assert_not_called()
            self.assertIn("BSD AUX RAW:",out.getvalue())
            self.assertIn("http': 0",out.getvalue())
