"""Offline Player Center team-type backfill. No network or production writes."""
from django.test import TestCase

from data_collector.api_football.paid_quota_policy import classify_task
from provider_data.archive_models import ProviderArchiveTask
from provider_data.archive_plan import enqueue, expand
from provider_data.models import Provider


class PlayerTeamClassificationBackfillTests(TestCase):
    def setUp(self):
        self.provider = Provider.objects.create(
            slug="api_football", name="API-Football",
        )

    def test_missing_team_flags_enqueue_one_native_id_lookup_not_per_season(self):
        enqueue(self.provider, "/players/teams", {"player": 276},
                kind="player", resource_id="276")
        parent = ProviderArchiveTask.objects.get(
            provider=self.provider, endpoint="/players/teams",
        )
        payload = {
            "parameters": {"player": "276"}, "errors": [],
            "response": [
                {"team": {"id": 6, "name": "Brazil"},
                 "seasons": [2010, 2011, 2012, 2013, 2016]},
                {"team": {"id": 85, "name": "PSG"},
                 "seasons": [2018, 2019, 2020]},
                {"team": {"id": 6, "name": "Brazil"},
                 "seasons": [2026]},
                {"team": {"id": 529, "name": "Barcelona", "national": False},
                 "seasons": [2015]},
            ],
        }
        expand(self.provider, parent, payload)
        requests = ProviderArchiveTask.objects.filter(
            provider=self.provider,
            resource_kind="player_team_classification",
            endpoint="/teams",
        )
        self.assertEqual(requests.count(), 2)
        self.assertEqual(
            {row.params["id"] for row in requests}, {6, 85},
        )
        self.assertTrue(all(classify_task(row) == "player" for row in requests))
        for row in requests:
            self.assertEqual(row.priority, 32)
        # Already saved tasks must not be re-created by other players using
        # the same national and club IDs.
        expand(self.provider, parent, payload)
        self.assertEqual(requests.count(), 2)
        self.assertTrue(ProviderArchiveTask.objects.filter(
            provider=self.provider, endpoint="/players",
            params__id=276, params__season=2010,
        ).exists())
