"""M2: each provider owns one strictly filtered source-native ACK cursor."""
import hashlib
import json
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from django.core.management import call_command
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
