"""Single-shot offline pipeline regression with real Django test DB."""
from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from football.models import Match, Season, Team, Tournament
from provider_data.management.commands.normalize_stored_provider_details import (
    candidates,
)
from provider_data.models import (
    Provider, ProviderMatchLink, ProviderRawSnapshot,
    ProviderMatchStatisticsObservation, ProviderSnapshotProcessing,
)


class StoredProviderNormalizationTests(TestCase):
    def setUp(self):
        self.now = timezone.now()
        tournament = Tournament.objects.create(name="Queue test league")
        season = Season.objects.create(tournament=tournament, name="2026")
        home = Team.objects.create(name="Home Club")
        away = Team.objects.create(name="Away Club")
        self.match = Match.objects.create(
            home_team=home, away_team=away, tournament=tournament,
            season=season, status="live", home_score=0, away_score=0,
            start_timestamp=self.now - timedelta(minutes=25),
        )
        self.goal = Provider.objects.create(
            slug="goal_api", name="GOAL", is_enabled=True
        )
        self.link = ProviderMatchLink.objects.create(
            provider=self.goal, match=self.match,
            external_match_id="native-701",
            source_kickoff=self.match.start_timestamp,
            is_safe=True, is_verified=True,
        )

    def _goal_snapshot(self):
        return ProviderRawSnapshot.objects.create(
            provider=self.goal, capability="team_match_stats",
            external_match_id="native-701", semantic_status="success",
            fetched_at=self.now - timedelta(minutes=3),
            payload={"data": {"match": {"fullTime": [
                {"type": "Shots Total", "home": 7, "away": 4},
                {"type": "Corners", "home": 0, "away": 3},
            ]}}},
        )

    def test_no_provider_http_preview_and_idempotent_typed_write(self):
        snap = self._goal_snapshot()
        stdout = StringIO()
        call_command(
            "normalize_stored_provider_details", limit=10,
            no_project=True, stdout=stdout,
        )
        self.assertIn("goal_api.ready", stdout.getvalue())
        self.assertFalse(
            ProviderMatchStatisticsObservation.objects.filter(
                snapshot=snap
            ).exists()
        )
        stdout = StringIO()
        call_command(
            "normalize_stored_provider_details",
            apply=True, limit=10, no_project=True, stdout=stdout,
        )
        self.assertIn("goal_api.saved", stdout.getvalue())
        observation = ProviderMatchStatisticsObservation.objects.get(
            snapshot=snap
        )
        self.assertEqual(observation.stats["home_shots"], 7)
        self.assertEqual(observation.stats["home_corners"], 0)
        self.assertEqual(snap.payload["data"]["match"]["fullTime"][0]["home"], 7)
        self.assertEqual(candidates("goal_api", 10), [])
        stdout = StringIO()
        call_command(
            "normalize_stored_provider_details",
            apply=True, limit=10, no_project=True, stdout=stdout,
        )
        self.assertIn("'selected': 0", stdout.getvalue())

    def test_existing_processing_without_failure_marker_still_eligible(self):
        snap = self._goal_snapshot()
        ProviderSnapshotProcessing.objects.create(
            snapshot=snap,
            normalization_status="pending",
            metadata={"identity": "resolved"},
        )
        self.assertEqual([x.pk for x in candidates("goal_api", 10)], [snap.pk])

    def test_failed_snapshot_is_not_retried_every_timer_tick(self):
        snap = self._goal_snapshot()
        ProviderSnapshotProcessing.objects.create(
            snapshot=snap,
            normalization_status="error",
            metadata={"offline_queue_error_version": "stored_provider_details_v1"},
        )
        self.assertEqual(candidates("goal_api", 10), [])

    def test_non_safe_and_non_matching_kickoff_never_normalized(self):
        self._goal_snapshot()
        self.link.is_safe = False
        self.link.save(update_fields=["is_safe"])
        self.assertFalse(candidates("goal_api", 10))
        self.link.is_safe = True
        self.link.source_kickoff = self.now + timedelta(minutes=50)
        self.link.save(update_fields=["is_safe", "source_kickoff"])
        stdout = StringIO()
        call_command(
            "normalize_stored_provider_details",
            apply=True, limit=10, no_project=True, stdout=stdout,
        )
        self.assertIn("ambiguous_identity", stdout.getvalue())
        self.assertFalse(ProviderMatchStatisticsObservation.objects.exists())

    def test_jleague_sfms02_uses_existing_parser_and_skips_cached(self):
        jleague = Provider.objects.create(
            slug="jleague_official", name="J.League", is_enabled=True
        )
        ProviderMatchLink.objects.create(
            provider=jleague, match=self.match,
            external_match_id="sfms02-722",
            source_kickoff=self.match.start_timestamp,
            is_safe=True, is_verified=True,
        )
        snap = ProviderRawSnapshot.objects.create(
            provider=jleague, capability="fixtures",
            external_match_id="sfms02-722",
            semantic_status="success",
            collector_version="jleague_sfms02_backfill_v1",
            fetched_at=self.now,
            payload={"original": "retained"},
        )
        stdout = StringIO()
        with patch(
            "provider_data.management.commands.normalize_stored_provider_details.call_command"
        ) as normalize:
            from provider_data.management.commands.normalize_stored_provider_details import (
                Command,
            )
            Command().handle(apply=True, limit=10, no_project=True)
        normalize.assert_called_once()
        args, kwargs = normalize.call_args
        self.assertEqual(args, ("normalize_jleague_data_details",))
        self.assertEqual(kwargs["snapshot_ids"], [snap.pk])
        self.assertTrue(kwargs["apply"])

    def test_wrong_jleague_collector_is_not_auto_processed(self):
        jleague = Provider.objects.create(
            slug="jleague_official", name="J.League", is_enabled=True
        )
        ProviderMatchLink.objects.create(
            provider=jleague, match=self.match,
            external_match_id="card-322",
            source_kickoff=self.match.start_timestamp,
            is_safe=True, is_verified=True,
        )
        ProviderRawSnapshot.objects.create(
            provider=jleague, capability="fixtures",
            external_match_id="card-322",
            semantic_status="success",
            collector_version="jleague_other_type_v1",
            fetched_at=self.now,
            payload={"original": "retained"},
        )
        self.assertEqual(candidates("jleague_official", 10), [])
