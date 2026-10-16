"""HTTP=0 source-native Product Sync v6 integration and safety tests."""
import copy
import hashlib
import json
from datetime import timedelta

from django.contrib.contenttypes.models import ContentType
from django.test import TestCase
from django.utils import timezone

from football.models import Team
from predictions.services.product_sync import (
    MODEL_ORDER, _field_names, import_product_payload,
)
from provider_data.archive_models import (
    ProviderArchiveEntityObservation, ProviderArchiveReceipt,
    ProviderArchiveTask,
)
from provider_data.models import Provider, ProviderEntityLink
from provider_data.product_delivery import (
    SECTION, export_provider_batch, import_provider_batch,
)
from provider_data.product_models import ProviderProductEntity


class ProviderProductDeliveryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.provider = Provider.objects.create(
            slug="api_football", name="API-Football",
        )
        cls.task = ProviderArchiveTask.objects.create(
            provider=cls.provider, endpoint="/players/profiles",
            params={"player": 701},
            request_hash="a" * 64,
        )

    def observation(self, *, native_id="701", data=None, when=None):
        data = data or {
            "player": {"id": int(native_id), "height": "181 cm",
                       "weight": "79 kg", "nationality": "Ukraine"},
            "new_future_field": {"unknown": [1, None, False]},
        }
        when = when or timezone.now()
        raw = json.dumps(data).encode()
        receipt = ProviderArchiveReceipt.objects.create(
            task=self.task,
            provider=self.provider,
            endpoint="/players/profiles",
            params={"player": int(native_id)},
            http_status=200,
            raw_sha256=hashlib.sha256(raw).hexdigest(),
            raw_body_gzip=b"",
            observed_at=when,
        )
        return ProviderArchiveEntityObservation.objects.create(
            provider=self.provider,
            receipt=receipt,
            entity_type="player",
            external_id=native_id,
            source_pointer="/response/0",
            observed_at=when,
            data=data,
        )

    def test_source_json_survives_v6_product_round_trip(self):
        obs = self.observation()
        section = export_provider_batch(after_id=0)
        self.assertEqual(section["through_id"], obs.pk)
        self.assertEqual(len(section["rows"]), 1)
        self.assertEqual(section["rows"][0]["canonical_id"], None)
        result = import_provider_batch(section)
        self.assertEqual(result["created"], 1)
        row = ProviderProductEntity.objects.get()
        self.assertEqual(row.data, obs.data)
        self.assertEqual(row.data["new_future_field"]["unknown"], [1, None, False])
        self.assertEqual(row.external_id, "701")
        self.assertEqual(row.raw_sha256, obs.receipt.raw_sha256)
        self.assertEqual(row.source_receipt_id, obs.receipt_id)
        self.assertEqual(import_provider_batch(section)["created"], 0)
        self.assertEqual(ProviderProductEntity.objects.count(), 1)

    def test_monotonic_latest_updates_not_reverse(self):
        original = self.observation()
        batch1 = export_provider_batch(after_id=0)
        import_provider_batch(batch1)
        newer = self.observation(
            data={"player": {"id": 701, "weight": "80 kg"}, "vendor_new": True},
            when=original.observed_at + timedelta(minutes=5),
        )
        batch2 = export_provider_batch(after_id=original.pk)
        self.assertEqual(batch2["through_id"], newer.pk)
        self.assertEqual(import_provider_batch(batch2)["updated"], 1)
        self.assertTrue(ProviderProductEntity.objects.get().data["vendor_new"])
        self.assertEqual(import_provider_batch(batch1)["updated"], 0)
        self.assertEqual(ProviderProductEntity.objects.count(), 1)

    def test_cursor_pages_do_not_advance_without_import(self):
        one = self.observation(native_id="701")
        two = self.observation(native_id="702")
        page = export_provider_batch(after_id=0, limit=1)
        self.assertEqual(page["through_id"], one.pk)
        self.assertTrue(page["has_more"])
        self.assertEqual(ProviderProductEntity.objects.count(), 0)
        again = export_provider_batch(after_id=0, limit=1)
        self.assertEqual(page, again)
        page2 = export_provider_batch(after_id=page["through_id"], limit=1)
        self.assertEqual(page2["through_id"], two.pk)
        self.assertFalse(page2["has_more"])

    def test_tampering_aborts_transaction_no_partial_rows(self):
        self.observation(native_id="701")
        self.observation(native_id="702")
        page = export_provider_batch(after_id=0)
        page["rows"][1]["data"]["new_future_field"] = {"bad": True}
        page["rows"][1]["identity_hash"] = "x" * 64
        with self.assertRaises(RuntimeError):
            import_provider_batch(page)
        self.assertEqual(ProviderProductEntity.objects.count(), 0)

    def test_no_fabricated_canonical_id_and_verified_link_only(self):
        team = Team.objects.create(name="Verified Football Club")
        ProviderEntityLink.objects.create(
            provider=self.provider, entity_type="team",
            external_id="45", external_name="Verified Football Club",
            canonical_content_type=ContentType.objects.get_for_model(Team),
            canonical_object_id=team.pk, is_verified=True,
            decision="accepted",
        )
        task = ProviderArchiveTask.objects.create(
            provider=self.provider, endpoint="/teams",
            request_hash="b" * 64,
        )
        raw = b'{"team":{"id":45},"venue":{"id":100}}'
        receipt = ProviderArchiveReceipt.objects.create(
            provider=self.provider, task=task, endpoint="/teams",
            http_status=200,
            raw_sha256=hashlib.sha256(raw).hexdigest(),
        )
        ProviderArchiveEntityObservation.objects.create(
            provider=self.provider, receipt=receipt,
            entity_type="team", external_id="45",
            source_pointer="/response/0", observed_at=timezone.now(),
            data={"team": {"id": 45}},
        )
        page = export_provider_batch(after_id=0)
        verified = next(r for r in page["rows"] if r["entity_type"] == "team")
        self.assertEqual(verified["canonical_model"], "football.team")
        self.assertEqual(verified["canonical_id"], team.pk)
        player = next(r for r in page["rows"] if r["entity_type"] == "player") if any(
            r["entity_type"] == "player" for r in page["rows"]
        ) else None
        self.assertIsNone(player)

    def test_native_section_v6_imports_in_existing_atomic_product_sync(self):
        obs = self.observation()
        section = export_provider_batch(after_id=0)
        sections = {
            label: {"fields": _field_names(label, model), "rows": []}
            for label, model in MODEL_ORDER
        }
        sections[SECTION] = section
        payload = {"schema_version": 6, "sections": sections}
        results = import_product_payload(payload, dry_run=True)
        self.assertEqual(results[SECTION]["created"], 1)
        self.assertEqual(ProviderProductEntity.objects.count(), 0)
        results = import_product_payload(payload)
        self.assertEqual(results[SECTION]["created"], 1)
        self.assertEqual(ProviderProductEntity.objects.get().source_observation_id,
                         obs.pk)
        self.assertEqual(import_product_payload(payload)[SECTION]["created"], 0)

    def test_lightweight_delta_requires_no_canonical_product_rows(self):
        from predictions.services.product_sync import (
            build_provider_archive_delta_payload,
            read_product_payload, write_product_payload,
        )
        import tempfile
        from pathlib import Path

        obs = self.observation()
        payload = build_provider_archive_delta_payload(after_id=0)
        self.assertEqual(payload["schema_version"], 6)
        self.assertEqual(payload["kind"], "provider_archive_delta_v1")
        self.assertEqual(set(payload["sections"]), {SECTION})
        with tempfile.TemporaryDirectory() as dirname:
            destination = Path(dirname) / "provider_delta.json.gz"
            write_product_payload(payload, destination)
            decoded = read_product_payload(destination)
        first = import_product_payload(decoded)
        self.assertEqual(first[SECTION]["created"], 1)
        self.assertEqual(first[SECTION]["through_id"], obs.pk)
        self.assertEqual(import_product_payload(decoded)[SECTION]["created"], 0)
        self.assertEqual(ProviderProductEntity.objects.count(), 1)

    def test_unknown_source_field_tampering_is_rejected(self):
        self.observation()
        batch = export_provider_batch(after_id=0)
        batch["rows"][0]["data"]["modified_in_transit"] = 123
        with self.assertRaisesRegex(RuntimeError, "modified during delivery"):
            import_provider_batch(batch)
        self.assertEqual(ProviderProductEntity.objects.count(), 0)

    def test_v6_payload_requires_native_section(self):
        sections = {
            label: {"fields": _field_names(label, model), "rows": []}
            for label, model in MODEL_ORDER
        }
        with self.assertRaises(RuntimeError):
            import_product_payload({"schema_version": 6, "sections": sections})
        self.assertEqual(ProviderProductEntity.objects.count(), 0)

    def test_archived_fixture_events_reach_match_center_without_canonical_raw(self):
        import gzip
        from django.core.management import call_command
        from football.models import Match, Season, Tournament
        from provider_data.archive_projection import project_archive_entities
        from provider_data.models import ProviderMatchLink
        from web.services.match_center import _latest_raw, _response

        home = Team.objects.create(name="Home 8888")
        away = Team.objects.create(name="Away 8888")
        league = Tournament.objects.create(name="Fixture Delivery League")
        season = Season.objects.create(tournament=league, name="2026")
        match = Match.objects.create(
            home_team=home, away_team=away, tournament=league,
            season=season, start_timestamp=timezone.now(),
            status="finished", home_score=1, away_score=0,
        )
        ProviderMatchLink.objects.create(
            provider=self.provider, match=match, external_match_id="8888",
            is_safe=True, is_verified=True,
        )
        task = ProviderArchiveTask.objects.create(
            provider=self.provider, endpoint="/fixtures/events",
            params={"fixture": 8888}, request_hash="d" * 64,
        )
        response = [{"time": {"elapsed": 6}, "type": "Goal",
                     "team": {"id": 91, "name": "Home 8888"},
                     "player": {"id": 701, "name": "Verified Player"}}]
        original = {"response": response}
        raw = json.dumps(original).encode()
        receipt = ProviderArchiveReceipt.objects.create(
            provider=self.provider, task=task,
            endpoint="/fixtures/events", params={"fixture": 8888},
            http_status=200, payload_json_valid=True,
            raw_body_gzip=gzip.compress(raw),
            raw_sha256=hashlib.sha256(raw).hexdigest(),
        )
        # The read-only inventory does not change a byte or issue HTTP.
        call_command("reindex_fixture_archive_details", "--after-id", "0")
        self.assertFalse(ProviderArchiveEntityObservation.objects.filter(
            receipt=receipt).exists())
        call_command("reindex_fixture_archive_details", "--apply")
        obs = ProviderArchiveEntityObservation.objects.get(receipt=receipt)
        self.assertEqual(obs.entity_type, "match_event")
        self.assertEqual(obs.external_id, "8888")
        self.assertEqual(obs.data["response"], response)
        call_command("reindex_fixture_archive_details", "--apply")
        self.assertEqual(ProviderArchiveEntityObservation.objects.filter(
            receipt=receipt).count(), 1)

        imported = import_provider_batch(export_provider_batch(after_id=0))
        self.assertEqual(imported["created"], 1)
        native = ProviderProductEntity.objects.get()
        self.assertEqual(native.canonical_model, "football.match")
        self.assertEqual(native.canonical_id, match.pk)
        self.assertEqual(_response(_latest_raw(match, "event")), response)
        self.assertIsNone(_latest_raw(match, "statistics"))

    def test_fixture_detail_without_verified_link_is_not_attached(self):
        from football.models import Match, Season, Tournament
        from provider_data.archive_projection import project_archive_entities
        from web.services.match_center import _latest_raw

        home = Team.objects.create(name="Unlinked Home")
        away = Team.objects.create(name="Unlinked Away")
        league = Tournament.objects.create(name="Unlinked League")
        season = Season.objects.create(tournament=league, name="2026")
        match = Match.objects.create(
            home_team=home, away_team=away, tournament=league,
            season=season, start_timestamp=timezone.now(),
        )
        task = ProviderArchiveTask.objects.create(
            provider=self.provider, endpoint="/fixtures/statistics",
            params={"fixture": 99999}, request_hash="e" * 64,
        )
        receipt = ProviderArchiveReceipt.objects.create(
            provider=self.provider, task=task,
            endpoint="/fixtures/statistics", params={"fixture": 99999},
            http_status=200, payload_json_valid=True,
            raw_sha256="f" * 64,
        )
        self.assertEqual(project_archive_entities(
            receipt, {"response": [{"team": {"id": 12}, "statistics": []}]}
        ), 1)
        import_provider_batch(export_provider_batch(after_id=0))
        native = ProviderProductEntity.objects.get()
        self.assertIsNone(native.canonical_id)
        self.assertIsNone(_latest_raw(match, "statistics"))

    def test_different_player_seasons_and_injury_fixtures_survive_delivery(self):
        from provider_data.product_delivery import identity_hash
        seasons = []
        for year in (2024, 2025):
            data = {
                "player": {"id": 701, "name": "Historical Player"},
                "statistics": [{
                    "team": {"id": 501, "name": "Verified Club"},
                    "league": {"id": 300, "name": "Verified League", "season": year},
                    "games": {"appearences": 23},
                }],
            }
            seasons.append(identity_hash("api_football", "player", 701,
                                         "/players", data=data))
            task = ProviderArchiveTask.objects.create(
                provider=self.provider, endpoint="/players",
                params={"season": year}, request_hash=str(year) * 16,
            )
            receipt = ProviderArchiveReceipt.objects.create(
                provider=self.provider, task=task, endpoint="/players",
                http_status=200, raw_sha256=str(year) * 16,
            )
            ProviderArchiveEntityObservation.objects.create(
                provider=self.provider, receipt=receipt,
                entity_type="player", external_id="701",
                source_pointer="/response/0", observed_at=timezone.now(),
                data=data,
            )
        self.assertNotEqual(*seasons)
        page = export_provider_batch(after_id=0)
        self.assertEqual(import_provider_batch(page)["created"], 2)
        self.assertEqual(set(ProviderProductEntity.objects.values_list(
            "identity_hash", flat=True)), set(seasons))

        injury_a = {"player": {"id": 701}, "fixture": {"id": 910}}
        injury_b = {"player": {"id": 701}, "fixture": {"id": 911}}
        self.assertNotEqual(
            identity_hash("api_football", "injury", 701, "/injuries", injury_a),
            identity_hash("api_football", "injury", 701, "/injuries", injury_b),
        )
        self.assertEqual(
            identity_hash("api_football", "player", 701, "/players/profiles"),
            identity_hash("api_football", "player", 701, "/players/profiles"),
        )

    def test_all_fixture_detail_sections_preserve_complete_source_rows(self):
        from football.models import Match, Season, Tournament
        from provider_data.archive_projection import project_archive_entities
        from provider_data.models import ProviderMatchLink
        from web.services.match_center import _latest_raw, _response

        home = Team.objects.create(name="Fixture Home")
        away = Team.objects.create(name="Fixture Away")
        tournament = Tournament.objects.create(name="Fixture League")
        season = Season.objects.create(tournament=tournament, name="2026")
        match = Match.objects.create(
            home_team=home, away_team=away, tournament=tournament,
            season=season, start_timestamp=timezone.now(), status="finished",
        )
        ProviderMatchLink.objects.create(
            provider=self.provider, match=match, external_match_id="9821",
            is_safe=True, is_verified=True,
        )
        examples = {
            "statistics": [{"team": {"id": 111, "name": "Fixture Home"},
                            "statistics": [{"type": "Total Shots", "value": 12}]}],
            "lineups": [{"team": {"id": 111, "name": "Fixture Home"},
                         "startXI": [{"player": {"id": 77, "name": "One"}}]}],
            "players": [{"team": {"id": 111, "name": "Fixture Home"},
                         "players": [{"player": {"id": 77, "name": "One"},
                                      "statistics": [{"games": {"rating": "7.9"}}]}]}],
        }
        for n, (kind, response) in enumerate(examples.items(), 1):
            endpoint = "/fixtures/" + kind
            task = ProviderArchiveTask.objects.create(
                provider=self.provider, endpoint=endpoint,
                params={"fixture": 9821}, request_hash=str(n) * 64,
            )
            receipt = ProviderArchiveReceipt.objects.create(
                provider=self.provider, task=task, endpoint=endpoint,
                params={"fixture": 9821}, http_status=200,
                raw_sha256="f" * 64,
            )
            self.assertEqual(
                project_archive_entities(receipt, {"response": response}), 1)
        section = export_provider_batch(after_id=0)
        self.assertEqual(len(section["rows"]), 3)
        import_provider_batch(section)
        for kind, response in examples.items():
            self.assertEqual(_response(_latest_raw(match, kind)), response)

