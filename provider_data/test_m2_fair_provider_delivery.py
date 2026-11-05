"""M2: each provider owns one strictly filtered source-native ACK cursor."""
import hashlib
import json
from datetime import datetime, timedelta, timezone as dt_timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from django.core.management import call_command
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.test import TestCase
from django.utils import timezone

from predictions.services.product_sync import (
    build_provider_archive_delta_payload,
    import_product_payload,
    read_product_payload,
)
from provider_data.archive_models import (
    ProviderArchiveEntityObservation, ProviderArchiveReceipt,
    ProviderArchiveTask,
)
from provider_data.models import Provider
from provider_data.product_delivery import (
    M2_SOURCES, SECTION, export_provider_batch,
)
from provider_data.product_models import ProviderProductEntity


class M2NineSourceDeliveryTests(TestCase):
    def setUp(self):
        self.now = timezone.now().replace(microsecond=0)
        self.events = {}
        for i, slug in enumerate(M2_SOURCES):
            provider = Provider.objects.create(
                slug=slug, name=f"Test {slug}", is_enabled=True,
            )
            task = ProviderArchiveTask.objects.create(
                provider=provider, endpoint="/native/team",
                request_hash=hashlib.sha256(slug.encode()).hexdigest(),
            )
            data = {"team": {"id": 1000+i, "name": slug}}
            raw = json.dumps(data).encode()
            receipt = ProviderArchiveReceipt.objects.create(
                provider=provider, task=task, endpoint="/native/team",
                observed_at=self.now + timedelta(seconds=i),
                http_status=200, payload_json_valid=True,
                raw_sha256=hashlib.sha256(raw).hexdigest(),
            )
            obs = ProviderArchiveEntityObservation.objects.create(
                provider=provider, receipt=receipt,
                entity_type="team", external_id=str(1000+i),
                source_pointer="/response/0",
                observed_at=receipt.observed_at, data=data,
            )
            self.events[slug] = obs

    def test_every_source_has_independent_export_and_import(self):
        self.assertEqual(len(M2_SOURCES), 9)
        seen = []
        for slug in M2_SOURCES:
            obs = self.events[slug]
            p = build_provider_archive_delta_payload(
                after_id=0, provider_slug=slug,
            )
            section = p["sections"][SECTION]
            self.assertEqual(p["schema_version"], 6)
            self.assertEqual(section["through_id"], obs.pk)
            self.assertEqual(section["after_id"], 0)
            self.assertEqual(section["skipped_count"], 0)
            self.assertEqual(len(section["rows"]), 1)
            self.assertEqual(section["rows"][0]["provider_slug"], slug)
            self.assertEqual(section["rows"][0]["data"], obs.data)
            # The existing importer validates source hashes and native scope.
            imported = import_product_payload(p, dry_run=False)[SECTION]
            self.assertEqual(imported["created"], 1)
            # Idempotent remote retry after ACK failure is harmless.
            again = import_product_payload(p)[SECTION]
            self.assertEqual(again["created"], 0)
            tail = build_provider_archive_delta_payload(
                after_id=obs.pk, provider_slug=slug,
            )["sections"][SECTION]
            self.assertEqual(tail["rows"], [])
            self.assertEqual(tail["through_id"], obs.pk)
            seen.append(slug)
        self.assertEqual(seen, list(M2_SOURCES))
        self.assertEqual(ProviderProductEntity.objects.count(), 9)

    def test_non_api_m2_source_preserves_kyiv_midnight_cutoff(self):
        # __date__gte=2026-10-01 in the active Kyiv timezone is equivalent to
        # UTC >= 2026-09-30 21:00:00 during summer time. No September API
        # player-card exception applies to this provider.
        with timezone.override("Europe/Kyiv"):
            base = self.events["promiedos"]
            cutoff = datetime(2026, 9, 30, 21, tzinfo=dt_timezone.utc)
            samples = (
                ("old", cutoff - timedelta(microseconds=1), "excluded"),
                ("boundary", cutoff, "included"),
            )
            for label, when, name in samples:
                receipt = ProviderArchiveReceipt.objects.create(
                    provider=base.provider, task=base.receipt.task,
                    endpoint="/native/team", observed_at=when,
                    http_status=200, payload_json_valid=True,
                    raw_sha256=hashlib.sha256(label.encode()).hexdigest(),
                )
                ProviderArchiveEntityObservation.objects.create(
                    provider=base.provider, receipt=receipt,
                    entity_type="team", external_id=label,
                    source_pointer="/response/0",
                    observed_at=when, data={"team": {"name": name}},
                )

            with CaptureQueriesContext(connection) as queries:
                batch = export_provider_batch(
                    after_id=0, provider_slug="promiedos",
                )
            exported = {row["external_id"] for row in batch["rows"]}
            self.assertNotIn("old", exported)
            self.assertIn("boundary", exported)
            self.assertIn(base.external_id, exported)

            observation_sql = [
                item["sql"] for item in queries
                if 'FROM "provider_data_providerarchiveentityobservation"' in item["sql"]
                and "ORDER BY" in item["sql"]
            ]
            self.assertTrue(observation_sql)
            self.assertNotIn("AT TIME ZONE", observation_sql[0])
            self.assertNotIn("/fixtures/lineups", observation_sql[0])

    def test_api_football_selector_keeps_legacy_player_exception(self):
        # The API-Football source must still see a validated September card;
        # this test checks *export selection* only, not publication approval.
        api = self.events["api_football"]
        past = datetime(2026, 9, 15, 12, tzinfo=dt_timezone.utc)
        receipt = ProviderArchiveReceipt.objects.create(
            provider=api.provider, task=api.receipt.task,
            endpoint="/players/squads", observed_at=past, http_status=200,
            raw_sha256="e" * 64, payload_json_valid=True,
        )
        obs = ProviderArchiveEntityObservation.objects.create(
            provider=api.provider, receipt=receipt, entity_type="player",
            external_id="712345", source_pointer="/response/players/0",
            observed_at=past, data={"id": 712345, "name": "Verified Card"},
        )
        result = export_provider_batch(
            after_id=0, provider_slug="api_football",
        )
        self.assertIn(obs.pk, [
            row["source_observation_id"] for row in result["rows"]
        ])

    def test_one_busy_source_cannot_take_another_lane_slot(self):
        api = self.events["api_football"]
        for j in range(25):
            ProviderArchiveEntityObservation.objects.create(
                provider=api.provider, receipt=api.receipt,
                entity_type="team", external_id=str(2000+j),
                source_pointer="/response/0",
                observed_at=self.now,
                data={"team": {"id": 2000+j, "name": "Another team"}},
            )
        for slug in M2_SOURCES:
            page = export_provider_batch(
                after_id=0, limit=1, provider_slug=slug,
            )
            self.assertEqual(len(page["rows"]), 1)
            self.assertEqual(page["rows"][0]["provider_slug"], slug)
            self.assertEqual(
                page["through_id"], self.events[slug].pk,
            )

    def test_inactive_source_returns_empty_not_foreign_data(self):
        for slug in M2_SOURCES:
            page = export_provider_batch(
                after_id=self.events[slug].pk,
                provider_slug=slug,
            )
            self.assertEqual(page["rows"], [])
            self.assertEqual(page["after_id"], page["through_id"])

    def test_invalid_or_mixed_selector_fails_closed(self):
        for bad in ("unknown", "oddspapi", "", 2, None):
            if bad is None:
                continue
            with self.assertRaises(ValueError):
                export_provider_batch(after_id=0, provider_slug=bad)
        with self.assertRaises(ValueError):
            export_provider_batch(
                after_id=0, provider_slug="api_football", player_only=True,
            )
        with self.assertRaises(ValueError):
            export_provider_batch(
                after_id=0, provider_slug="api_football", career_only=True,
            )

    def test_management_command_writes_valid_provider_scoped_v6_payload(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "native.json.gz"
            call_command(
                "export_magicscore_provider_delta",
                "--provider", "promiedos", "--after-id", "0",
                "--output", str(path),
            )
            payload = read_product_payload(path)
            rows = payload["sections"][SECTION]["rows"]
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["provider_slug"], "promiedos")
            self.assertEqual(ProviderProductEntity.objects.count(), 0)
