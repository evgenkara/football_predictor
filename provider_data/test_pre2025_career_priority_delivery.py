"""Dedicated historical career delivery: source-native, no HTTP, no skipped cursors."""
import hashlib
import json
from datetime import datetime, timezone as dt_timezone
from tempfile import TemporaryDirectory
from pathlib import Path
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from predictions.services.product_sync import build_provider_archive_delta_payload
from provider_data.archive_models import (
    ProviderArchiveEntityObservation, ProviderArchiveReceipt, ProviderArchiveTask,
)
from provider_data.models import Provider
from provider_data.product_delivery import export_provider_batch, import_provider_batch
from provider_data.product_models import ProviderProductEntity
from web.services.native_player_sections import player_profile


class Pre2025CareerPriorityDeliveryTests(TestCase):
    def setUp(self):
        self.api = Provider.objects.create(slug="api_football", name="API-Football")
        self.bsd = Provider.objects.create(slug="bsd_football", name="BSD")
        self.now = timezone.now()

    def observe(self, provider, kind, endpoint, pid, data, *, params=None, task_kind="player"):
        params = params or {"player": pid}
        task = ProviderArchiveTask.objects.create(
            provider=provider, endpoint=endpoint, params=params,
            resource_kind=task_kind, resource_id=str(pid),
            request_hash=f"{ProviderArchiveTask.objects.count() + 1:064x}",
        )
        raw = json.dumps({"response": [data]}).encode("utf-8")
        receipt = ProviderArchiveReceipt.objects.create(
            provider=provider, task=task, endpoint=endpoint,
            params=params, http_status=200, payload_json_valid=True,
            raw_sha256=hashlib.sha256(raw).hexdigest(),
            observed_at=self.now,
        )
        return ProviderArchiveEntityObservation.objects.create(
            provider=provider, receipt=receipt,
            entity_type=kind, external_id=str(pid),
            source_pointer="/response/0", observed_at=self.now, data=data,
        )

    def test_priority_cursor_contains_only_old_native_career_and_classification(self):
        pid = 563
        self.observe(self.api, "player", "/players/profiles", pid,
                     {"player": {"id": pid, "name": "Real Player"}})
        self.observe(self.api, "match", "/fixtures", 81,
                     {"fixture": {"id": 81}}, params={"id": 81})
        membership = self.observe(
            self.api, "player_team_history", "/players/teams", pid,
            {"player_id": pid, "teams": [
                {"team": {"id": 101, "name": "Club"},
                 "seasons": [2019, 2024, 2025]}
            ]},
        )
        old = self.observe(
            self.api, "player", "/players", pid, {
                "player": {"id": pid, "name": "Real Player"},
                "statistics": [{
                    "team": {"id": 101, "name": "Club"},
                    "league": {"id": 10, "name": "League", "season": 2024},
                    "games": {"appearences": 10, "minutes": 850},
                }],
            }, params={"id": pid, "season": 2024},
            task_kind="player_season",
        )
        self.observe(
            self.api, "player", "/players", pid, {
                "player": {"id": pid, "name": "Real Player"},
                "statistics": [{
                    "team": {"id": 101, "name": "Club"},
                    "league": {"id": 10, "name": "League", "season": 2025},
                }],
            }, params={"id": pid, "season": 2025},
            task_kind="player_season",
        )
        classification = self.observe(
            self.api, "team", "/teams", 101,
            {"team": {"id": 101, "name": "Club", "national": False}},
            params={"id": 101}, task_kind="player_team_classification",
        )
        self.observe(
            self.api, "team", "/teams", 102,
            {"team": {"id": 102, "name": "Other", "national": True}},
            params={"id": 102}, task_kind="team",
        )
        self.observe(self.bsd, "player_team_history", "/players/teams", 555,
                     {"player_id": 555, "teams": []})

        # Older saved RAW must reach the dedicated career cursor too.
        preoct = datetime(2026, 9, 15, tzinfo=dt_timezone.utc)
        ProviderArchiveEntityObservation.objects.filter(
            pk__in=[membership.pk, old.pk, classification.pk],
        ).update(observed_at=preoct)

        with patch("requests.sessions.Session.request",
                   side_effect=AssertionError("No provider HTTP")):
            page = export_provider_batch(after_id=0, career_only=True)
            ids = [r["source_observation_id"] for r in page["rows"]]
            self.assertEqual(ids, [membership.pk, old.pk, classification.pk])
            self.assertEqual(page["through_id"], classification.pk)
            payload = build_provider_archive_delta_payload(
                after_id=0, career_only=True,
            )
            self.assertEqual(payload["sections"]["provider_data.ProductEntity"], page)
            self.assertEqual(import_provider_batch(page)["created"], 3)
            self.assertEqual(import_provider_batch(page)["created"], 0)
            self.assertEqual(
                export_provider_batch(after_id=page["through_id"], career_only=True)["rows"],
                [],
            )

        # The profile can now render the verified old season without waiting
        # for the older general and standard player cursors.
        profile = player_profile(pid)
        self.assertIsNotNone(profile)
        self.assertTrue(any(
            c["season"] == 2024 for c in profile["career_table"]["clubs"]
        ))

    def test_management_command_exports_career_only_package(self):
        obs = self.observe(
            self.api, "player_team_history", "/players/teams", 563,
            {"player_id": 563, "teams": []},
        )
        with TemporaryDirectory() as folder:
            dest = Path(folder) / "career.json.gz"
            call_command(
                "export_magicscore_provider_delta",
                output=str(dest), after_id=0, career_only=True,
            )
            import gzip
            with gzip.open(dest, "rt", encoding="utf-8") as fh:
                payload = json.load(fh)
            section = payload["sections"]["provider_data.ProductEntity"]
            self.assertEqual(section["through_id"], obs.pk)
            self.assertEqual(len(section["rows"]), 1)
