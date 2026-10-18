"""Integration: legacy immutable API-Football RAW -> career -> site; HTTP=0."""
import gzip
import hashlib
import json
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from provider_data.archive_models import (
    ProviderArchiveEntityObservation, ProviderArchiveReceipt,
    ProviderArchiveTask,
)
from provider_data.archive_plan import task_key
from provider_data.models import Provider
from provider_data.product_delivery import export_provider_batch, import_provider_batch
from web.services.native_player_sections import player_profile


class PlayerCareerRawRecoveryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.provider = Provider.objects.create(
            slug="api_football", name="API-Football",
        )

    def saved(self, endpoint, params, response, *, echoed=None, status=200):
        task = ProviderArchiveTask.objects.create(
            provider=self.provider, endpoint=endpoint, params=params,
            request_hash=task_key(endpoint, params),
            resource_kind="player",
        )
        data = {"response": response, "parameters": echoed or params}
        body = json.dumps(data).encode()
        return ProviderArchiveReceipt.objects.create(
            provider=self.provider, task=task, endpoint=endpoint,
            params=params, http_status=status, payload_json_valid=True,
            raw_body_gzip=gzip.compress(body), raw_body_size=len(body),
            raw_sha256=hashlib.sha256(body).hexdigest(),
            observed_at=timezone.now(),
        )

    def test_recovers_all_players_and_seasons_without_http_or_duplicates(self):
        pid = 563
        self.saved("/players/teams", {"player": pid}, [
            {"team": {"id": 11, "name": "Old FC"},
             "seasons": [2022, 2023]},
            {"team": {"id": 22, "name": "Current FC"},
             "seasons": [2024, 2025, 2026]},
        ])
        self.saved("/players/seasons", {"player": pid}, [
            2021, 2022, 2023, 2024, 2025, 2026,
        ])
        self.saved("/players", {"id": pid, "season": 2026}, [{
            "player": {"id": pid, "name": "Sample Player",
                       "photo": "https://media.api-sports.io/football/players/563.png"},
            "statistics": [{
                "team": {"id": 22, "name": "Current FC"},
                "league": {"id": 10, "name": "League", "season": 2026},
                "games": {"appearences": 25, "minutes": 2000},
                "goals": {"total": 4},
            }],
        }])
        self.saved("/transfers", {"player": pid}, [{
            "player": {"id": pid, "name": "Sample Player"},
            "transfers": [{
                "date": "2024-07-01", "type": "Transfer",
                "teams": {
                    "out": {"id": 11, "name": "Old FC"},
                    "in": {"id": 22, "name": "Current FC"},
                },
            }],
        }])
        self.saved("/players/profiles", {"player": 702}, [{
            "player": {"id": 702, "name": "Another Player"},
        }])
        self.saved("/injuries", {"player": pid}, [{
            "player": {"id": pid, "name": "Sample Player"},
            "fixture": {"id": 42, "date": "2025-02-02T12:00:00+00:00"},
            "reason": "Injury",
        }])

        out = StringIO()
        with patch("requests.sessions.Session.request",
                   side_effect=AssertionError("No network permitted")):
            call_command("backfill_player_career_raw", stdout=out)
        self.assertIn("DB_WRITES=0", out.getvalue())
        self.assertEqual(ProviderArchiveEntityObservation.objects.count(), 0)
        self.assertFalse(ProviderArchiveTask.objects.filter(
            endpoint="/players", params__season=2021,
        ).exists())

        with patch("requests.sessions.Session.request",
                   side_effect=AssertionError("No network permitted")):
            call_command("backfill_player_career_raw", "--apply",
                         stdout=StringIO())

        kinds = set(ProviderArchiveEntityObservation.objects.values_list(
            "entity_type", flat=True,
        ))
        self.assertEqual(kinds, {
            "player", "player_team_history", "transfer_history", "injury",
        })
        seasons = set(ProviderArchiveTask.objects.filter(
            endpoint="/players", params__id=pid,
        ).values_list("params__season", flat=True))
        self.assertEqual(seasons, set(range(2021, 2027)))

        page = export_provider_batch(after_id=0, player_only=True)
        # A player-only section can be consumed by the established v6 importer.
        self.assertEqual(len(page["rows"]), 5)
        import_provider_batch(page)
        self.assertEqual(player_profile(702)["player"]["name"], "Another Player")
        profile = player_profile(pid)
        self.assertEqual(
            {r["season"] for r in profile["career_by_season"]},
            set(range(2022, 2027)),
        )
        self.assertEqual(profile["transfers"][0]["date_display"], "01.07.2024")
        self.assertEqual(profile["injury_reports"][0]["date_display"], "02.02.2025")
        self.assertEqual(self.client.get(f"/player/{pid}/").status_code, 200)

        count = ProviderArchiveEntityObservation.objects.count()
        tasks = ProviderArchiveTask.objects.count()
        call_command("backfill_player_career_raw", "--apply",
                     stdout=StringIO())
        self.assertEqual(ProviderArchiveEntityObservation.objects.count(), count)
        self.assertEqual(ProviderArchiveTask.objects.count(), tasks)

    def test_rejects_echoed_foreign_player_and_http_errors(self):
        self.saved("/players/teams", {"player": 7}, [{
            "team": {"id": 1, "name": "Foreign"},
            "seasons": [2022],
        }], echoed={"player": 8})
        self.saved("/players/teams", {"player": 9}, [{
            "team": {"id": 1, "name": "Blocked"},
            "seasons": [2023],
        }], status=403)
        call_command("backfill_player_career_raw", "--apply",
                     stdout=StringIO())
        self.assertEqual(ProviderArchiveEntityObservation.objects.count(), 0)
        self.assertFalse(ProviderArchiveTask.objects.filter(
            endpoint="/players", params__season__in=[2022, 2023],
        ).exists())
