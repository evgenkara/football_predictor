"""End-to-end offline stats recovery: provider RAW -> local Match Center -> VPS delta."""
from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from football.models import Match, RawMatchData, Season, Team, Tournament
from predictions.services.product_sync import build_live_delta_payload
from provider_data.models import (
    Provider, ProviderMatchLink, ProviderRawSnapshot, ProviderSnapshotCapability,
)
from provider_data.services.promiedos_statistics_bridge import (
    normalize_gamecenter_statistics, project_gamecenter_statistics,
)
from web.services.match_center import build_match_live_state, build_match_center


class PromiedosStatisticsBridgeTests(TestCase):
    def setUp(self):
        self.now = timezone.now()
        league = Tournament.objects.create(name="Second source test")
        season = Season.objects.create(tournament=league, name="2026")
        home = Team.objects.create(name="Alpha")
        away = Team.objects.create(name="Beta")
        self.match = Match.objects.create(
            home_team=home, away_team=away, tournament=league, season=season,
            start_timestamp=self.now - timedelta(minutes=25),
            status="live", home_score=1, away_score=0,
        )
        self.provider = Provider.objects.create(
            slug="promiedos", name="Promiedos", is_enabled=True,
        )
        self.link = ProviderMatchLink.objects.create(
            provider=self.provider, match=self.match, external_match_id="12345",
            source_kickoff=self.match.start_timestamp,
            is_safe=True, is_verified=True,
        )
        self.snapshot = ProviderRawSnapshot.objects.create(
            provider=self.provider, capability="team_match_stats",
            endpoint="/gamecenter/12345", request_key="gamecenter:12345",
            external_match_id="12345", semantic_status="success",
            fetched_at=self.now - timedelta(minutes=2),
            metadata={"canonical_match_id": self.match.pk},
            payload={"game": {"statistics": [
                {"name": "Ball Possession", "values": ["61%", "39%"]},
                {"name": "Total Shots", "values": [7, 3]},
                {"name": "Corner Kicks", "values": [2, 1]},
                {"name": "Unsupported", "values": [4, 8]},
            ]}},
        )
        ProviderSnapshotCapability.objects.create(
            snapshot=self.snapshot, capability="team_match_stats",
            semantic_status="success", item_count=5,
        )

    def test_verified_provider_detail_is_visible_and_exported(self):
        self.assertEqual(project_gamecenter_statistics(now=self.now), (1, 1, 0))
        raw = RawMatchData.objects.get(match=self.match, provider="promiedos")
        self.assertEqual(raw.data["_source"]["snapshot_id"], self.snapshot.pk)
        state = build_match_live_state(self.match)
        self.assertTrue(state["has_statistics"])
        self.assertEqual(state["statistics_source"], "promiedos")
        by_key = {x["key"]: x for x in state["statistics"]}
        self.assertEqual(by_key["Total Shots"]["home"], "7")
        self.assertEqual(by_key["Ball Possession"]["away"], "39%")
        self.assertNotIn("Unsupported", by_key)
        center = build_match_center(self.match)
        self.assertTrue(center["has_statistics"])
        self.assertEqual(center["statistics_source"], "promiedos")
        packet = build_live_delta_payload(
            since=self.now - timedelta(minutes=10), now=timezone.now(),
        )
        raws = packet["sections"]["football.RawMatchData"]["rows"]
        self.assertIn(raw.pk, [x["id"] for x in raws])
        self.assertIn("promiedos", [x["provider"] for x in raws])
        self.assertEqual(project_gamecenter_statistics(now=self.now), (1, 0, 1))

    def test_explicit_target_excludes_other_matches(self):
        missing_pk = self.match.pk + 1000
        self.assertEqual(
            project_gamecenter_statistics(
                now=self.now, match_ids={missing_pk},
            ), (0, 0, 0),
        )
        self.assertFalse(RawMatchData.objects.exists())
        self.assertEqual(
            project_gamecenter_statistics(
                now=self.now, match_ids={self.match.pk},
            ), (1, 1, 0),
        )
        self.assertEqual(
            RawMatchData.objects.filter(match=self.match, provider="promiedos").count(), 1,
        )

    def test_unverified_native_link_does_not_project(self):
        self.link.is_verified = False
        self.link.save(update_fields=["is_verified"])
        self.assertEqual(project_gamecenter_statistics(now=self.now), (0, 0, 0))
        self.assertFalse(RawMatchData.objects.filter(provider="promiedos").exists())

    def test_unapproved_provider_does_not_project(self):
        self.provider.is_enabled = False
        self.provider.save(update_fields=["is_enabled"])
        self.assertEqual(project_gamecenter_statistics(now=self.now), (0, 0, 0))

    def test_stale_live_details_are_not_materialized(self):
        ProviderRawSnapshot.objects.filter(pk=self.snapshot.pk).update(
            fetched_at=self.now - timedelta(minutes=30),
        )
        self.assertEqual(project_gamecenter_statistics(now=self.now), (0, 0, 0))

    def test_api_football_precedence_is_preserved(self):
        project_gamecenter_statistics(now=self.now)
        RawMatchData.objects.create(
            match=self.match, provider="api_football", data_type="statistics",
            data={"response": [
                {"team": {"name": "Alpha"}, "statistics": [
                    {"type": "Total Shots", "value": 99},
                ]},
                {"team": {"name": "Beta"}, "statistics": [
                    {"type": "Total Shots", "value": 1},
                ]},
            ]},
        )
        state = build_match_live_state(self.match)
        self.assertEqual(state["statistics_source"], "api_football")
        self.assertEqual(
            {x["key"]: x for x in state["statistics"]}["Total Shots"]["home"], 99,
        )

    def test_no_guesswork_for_ambiguous_or_empty_values(self):
        self.assertEqual(normalize_gamecenter_statistics(
            {"game": {"statistics": [
                {"name": "Total Shots", "values": [True, 9]},
                {"name": "Ball Possession", "values": ["?", "55%"]},
                {"name": "Unsupported", "values": [5, 4]},
            ]}}, self.match), [])

    def test_source_timestamp_bounds_live_display(self):
        project_gamecenter_statistics(now=self.now)
        raw = RawMatchData.objects.get(match=self.match, provider="promiedos")
        altered = dict(raw.data)
        source = dict(altered["_source"])
        source["snapshot_fetched_at"] = (
            self.now - timedelta(minutes=45)
        ).isoformat()
        altered["_source"] = source
        RawMatchData.objects.filter(pk=raw.pk).update(data=altered)
        state = build_match_live_state(self.match)
        self.assertFalse(state["has_statistics"])

    def test_disabled_capability_cannot_promote_stats(self):
        ProviderSnapshotCapability.objects.filter(snapshot=self.snapshot).update(
            semantic_status="empty",
        )
        self.assertEqual(project_gamecenter_statistics(now=self.now), (1, 0, 1))
