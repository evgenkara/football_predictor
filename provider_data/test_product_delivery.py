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

    def test_player_priority_stream_includes_only_career_team_types(self):
        # New native team classifications must not sit behind a huge general
        # archive cursor; old bulk club catalogue entries stay on that stream.
        player = self.observation(native_id="701")
        observations = []
        for tid, kind, token in (
            (6, "player_team_classification", "b"),
            (85, "league_season", "c"),
            (529, "team", "d"),
        ):
            params = (
                {"league": 61, "season": 2026}
                if kind == "league_season" else {"id": tid}
            )
            task = ProviderArchiveTask.objects.create(
                provider=self.provider, endpoint="/teams",
                params=params, resource_id=str(tid),
                resource_kind=kind, request_hash=token * 64,
            )
            data = {"team": {
                "id": tid, "name": "Brazil" if tid == 6 else "PSG",
                "national": tid == 6,
            }}
            raw = json.dumps(data).encode()
            receipt = ProviderArchiveReceipt.objects.create(
                task=task, provider=self.provider, endpoint="/teams",
                params=params, http_status=200,
                raw_sha256=hashlib.sha256(raw).hexdigest(),
                raw_body_gzip=b"", observed_at=timezone.now(),
            )
            observations.append(
                ProviderArchiveEntityObservation.objects.create(
                    provider=self.provider, receipt=receipt,
                    entity_type="team", external_id=str(tid),
                    source_pointer="/response/0",
                    observed_at=timezone.now(), data=data,
                )
            )
        page = export_provider_batch(after_id=0, player_only=True)
        ids = {(row["entity_type"], row["external_id"])
               for row in page["rows"]}
        self.assertIn(("player", player.external_id), ids)
        self.assertIn(("team", "6"), ids)
        self.assertNotIn(("team", "85"), ids)
        # Already captured exact-ID /teams metadata is also delivered.
        self.assertIn(("team", "529"), ids)
        self.assertEqual(page["through_id"], observations[2].pk)
        result = import_provider_batch(page)
        self.assertEqual(result["created"], 3)
        national = ProviderProductEntity.objects.get(
            provider_slug="api_football", entity_type="team",
            external_id="6", source_endpoint="/teams",
        )
        self.assertIs(national.data["team"]["national"], True)
        self.assertEqual(import_provider_batch(page)["created"], 0)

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

    def test_september_ordinary_profile_remains_blocked_at_import(self):
        from datetime import datetime, timezone as dt_timezone
        self.observation()
        page = export_provider_batch(after_id=0)
        page["rows"][0]["observed_at"] = datetime(
            2026, 9, 15, tzinfo=dt_timezone.utc
        ).isoformat()
        with self.assertRaisesRegex(RuntimeError, "predates October 1"):
            import_provider_batch(page)
        self.assertFalse(ProviderProductEntity.objects.exists())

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
        page = export_provider_batch(after_id=0)
        self.assertEqual(page["rows"], [])
        self.assertEqual(page["skipped_count"], 1)
        imported = import_provider_batch(page)
        self.assertEqual(imported["created"], 0)
        self.assertFalse(ProviderProductEntity.objects.exists())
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
            expected_projected = 1 if kind == "statistics" else 2
            self.assertEqual(
                project_archive_entities(receipt, {"response": response}),
                expected_projected,
            )
        section = export_provider_batch(after_id=0)
        # Three lossless fixture-detail rows PLUS two strictly source-native
        # player cards from the XI and per-match rating payloads.
        self.assertEqual(len(section["rows"]), 5)
        fixture_rows = [
            row for row in section["rows"]
            if row["entity_type"].startswith("match_")
        ]
        card_rows = [
            row for row in section["rows"] if row["entity_type"] == "player"
        ]
        self.assertEqual(
            {row["entity_type"] for row in fixture_rows},
            {"match_statistics", "match_lineups", "match_players"},
        )
        self.assertEqual(
            {row["source_endpoint"] for row in card_rows},
            {"/fixtures/lineups", "/fixtures/players"},
        )
        self.assertTrue(all(row["external_id"] == "77" for row in card_rows))
        self.assertEqual(import_provider_batch(section)["created"], 5)
        for kind, response in examples.items():
            self.assertEqual(_response(_latest_raw(match, kind)), response)



class MassFixturePlayerCardsTests(TestCase):
    """Fixture-derived profiles use exact native IDs and public season gating."""

    @classmethod
    def setUpTestData(cls):
        from football.models import Match, Season, Tournament
        from provider_data.models import ProviderMatchLink

        cls.provider = Provider.objects.create(
            slug="api_football", name="API-Football"
        )
        league = Tournament.objects.create(name="Player Cards League")
        season = Season.objects.create(tournament=league, name="2026/27")
        prev = Season.objects.create(tournament=league, name="2025/26")
        old = Season.objects.create(tournament=league, name="2024/25")
        home = Team.objects.create(name="Cards Home")
        away = Team.objects.create(name="Cards Away")
        cls.matches = {}
        for kind, year in (("current", season), ("previous", prev), ("old", old)):
            match = Match.objects.create(
                tournament=league, season=year,
                home_team=home, away_team=away,
                start_timestamp=timezone.now() - timedelta(
                    days={"current": 15, "previous": 390, "old": 900}[kind]
                ),
                status="finished",
            )
            native_id = {"current": 88001, "previous": 88003, "old": 88002}[kind]
            ProviderMatchLink.objects.create(
                provider=cls.provider, match=match,
                external_match_id=str(native_id),
                is_verified=True, is_safe=True,
            )
            cls.matches[kind] = (match, native_id)

    def fixture_receipt(self, fixture_id, endpoint="/fixtures/lineups"):
        task = ProviderArchiveTask.objects.create(
            provider=self.provider, endpoint=endpoint,
            params={"fixture": fixture_id},
            request_hash="%064x" % (fixture_id + len(endpoint)),
        )
        return ProviderArchiveReceipt.objects.create(
            provider=self.provider, task=task, endpoint=endpoint,
            params={"fixture": fixture_id}, http_status=200,
            raw_sha256="b" * 64,
            observed_at=timezone.now(), payload_json_valid=True,
        )

    def test_new_fixture_projection_native_card_and_public_html(self):
        from provider_data.archive_projection import project_archive_entities
        from web.services.native_player_sections import (
            player_profile, player_url, published_player_ids,
        )

        receipt = self.fixture_receipt(self.matches["current"][1])
        fixture_id = self.matches["current"][1]
        payload = {"response": [{
            "team": {"id": 451, "name": "Home Club"},
            "startXI": [
                {"player": {"id": 711, "name": "Real Player",
                            "pos": "D", "number": 4}},
                {"player": {"id": 712, "name": "Real Second"}},
            ],
            "substitutes": [
                {"player": {"id": 711, "name": "Real Player"}},
            ],
        }]}
        self.assertEqual(project_archive_entities(receipt, payload), 3)
        page = export_provider_batch(after_id=0)
        players = [row for row in page["rows"] if row["entity_type"] == "player"]
        self.assertEqual({p["external_id"] for p in players}, {"711", "712"})
        self.assertTrue(all(p["source_endpoint"] == "/fixtures/lineups"
                            for p in players))
        self.assertEqual(import_provider_batch(page)["created"], 3)
        self.assertEqual(published_player_ids([711, 712]), {"711", "712"})
        self.assertEqual(player_url(711), "/player/711/")
        profile = player_profile(711)
        self.assertEqual(profile["player"]["name"], "Real Player")
        self.assertEqual(profile["player"]["number"], 4)
        self.assertEqual(profile["player"]["position"], "D")
        self.assertEqual(profile["career_by_season"], [])
        self.assertEqual(self.client.get(player_url(711)).status_code, 200)

    def test_backfill_from_saved_match_details_is_idempotent(self):
        from django.core.management import call_command
        from web.services.native_player_sections import published_player_ids

        match, fixture_id = self.matches["current"]
        receipt = self.fixture_receipt(fixture_id, "/fixtures/players")
        saved = ProviderArchiveEntityObservation.objects.create(
            provider=self.provider, receipt=receipt,
            entity_type="match_players", external_id=str(fixture_id),
            source_pointer="/response", observed_at=timezone.now(),
            data={"fixture_id": fixture_id, "response": [{
                "team": {"id": 451}, "players": [{
                    "player": {"id": 777, "name": "Saved Player",
                               "photo": "https://media.api-sports.io/football/players/777.png"},
                    "statistics": [{"games": {"position": "Midfielder",
                                              "number": 10}}],
                }],
            }]},
        )
        # Original API receipt was captured before the ordinary Oct-1
        # Product Sync horizon, but its canonical fixture is still in the
        # CURRENT league season. New observations must reach the VPS.
        from datetime import datetime, timezone as dt_timezone
        pre_october = datetime(2026, 9, 15, 12, tzinfo=dt_timezone.utc)
        receipt.observed_at = pre_october
        receipt.save(update_fields=["observed_at"])
        saved.observed_at = pre_october
        saved.save(update_fields=["observed_at"])
        call_command("backfill_fixture_player_cards", "--apply")
        cards = ProviderArchiveEntityObservation.objects.filter(
            receipt=receipt, entity_type="player",
        )
        self.assertEqual(cards.count(), 1)
        self.assertEqual(cards.first().data["fixture_id"], fixture_id)
        call_command("backfill_fixture_player_cards", "--apply")
        self.assertEqual(cards.count(), 1)
        page = export_provider_batch(after_id=saved.pk)
        self.assertEqual(len(page["rows"]), 1)
        import_provider_batch(page)
        self.assertEqual(published_player_ids([777]), {"777"})
        from web.services.native_player_sections import player_profile
        profile = player_profile(777)
        self.assertEqual(profile["player"]["name"], "Saved Player")
        self.assertEqual(profile["player"]["position"], "Midfielder")
        self.assertEqual(profile["player"]["number"], 10)
        self.assertEqual(profile["statistics"], [])  # match is not a season
        self.assertEqual(self.client.get("/player/777/").status_code, 200)

    def test_offline_backfill_saved_club_registration_players(self):
        from django.core.management import call_command
        from web.services.native_player_sections import published_player_ids

        task = ProviderArchiveTask.objects.create(
            provider=self.provider, endpoint="/players/squads",
            params={"team": 451}, request_hash="f" * 64,
        )
        receipt = ProviderArchiveReceipt.objects.create(
            provider=self.provider, task=task,
            endpoint="/players/squads", params={"team": 451},
            http_status=200, observed_at=timezone.now(),
            raw_sha256="c" * 64,
        )
        parent = ProviderArchiveEntityObservation.objects.create(
            provider=self.provider, receipt=receipt,
            entity_type="team_squad", external_id="451",
            source_pointer="/response/0", observed_at=timezone.now(),
            data={"team": {"id": 451}, "players": [
                {"id": 772, "name": "Saved Registered Player"},
                {"id": 773, "name": "Registered Second"},
            ]},
        )
        from datetime import datetime, timezone as dt_timezone
        pre_october = datetime(2026, 9, 15, 12, tzinfo=dt_timezone.utc)
        receipt.observed_at = pre_october
        receipt.save(update_fields=["observed_at"])
        parent.observed_at = pre_october
        parent.save(update_fields=["observed_at"])
        call_command("backfill_fixture_player_cards", "--apply")
        self.assertEqual(ProviderArchiveEntityObservation.objects.filter(
            receipt=receipt, entity_type="player",
        ).count(), 2)
        page = export_provider_batch(after_id=parent.pk)
        self.assertEqual(len(page["rows"]), 2)
        import_provider_batch(page)
        self.assertEqual(published_player_ids([772, 773]), {"772", "773"})
        self.assertEqual(self.client.get("/player/772/").status_code, 200)

    def test_registered_squad_rejects_mismatched_native_owner(self):
        from provider_data.archive_projection import (
            project_team_squad_player_cards,
        )
        task = ProviderArchiveTask.objects.create(
            provider=self.provider, endpoint="/players/squads",
            params={"team": 451}, request_hash="e" * 64,
        )
        receipt = ProviderArchiveReceipt.objects.create(
            provider=self.provider, task=task,
            endpoint="/players/squads", params={"team": 451},
            http_status=200, raw_sha256="d" * 64,
        )
        parent = ProviderArchiveEntityObservation.objects.create(
            provider=self.provider, receipt=receipt,
            entity_type="team_squad", external_id="451",
            source_pointer="/response/0", observed_at=timezone.now(),
            data={"team": {"id": 452}, "players": [
                {"id": 772, "name": "Wrong Club"},
            ]},
        )
        self.assertEqual(project_team_squad_player_cards(parent), 0)
        self.assertEqual(ProviderArchiveEntityObservation.objects.filter(
            receipt=receipt, entity_type="player",
        ).count(), 0)

    def test_old_and_unverified_fixture_players_are_not_public(self):
        from provider_data.archive_projection import project_archive_entities

        old_fixture = self.matches["old"][1]
        for fid, pid in ((old_fixture, 809), (999999, 810)):
            receipt = self.fixture_receipt(fid)
            project_archive_entities(receipt, {"response": [{
                "team": {"id": 451},
                "startXI": [{"player": {"id": pid, "name": "Archived Player"}}],
            }]})
        page = export_provider_batch(after_id=0)
        self.assertEqual(page["rows"], [])
        self.assertEqual(page["skipped_count"], 4)
        self.assertEqual(import_provider_batch(page)["created"], 0)
        self.assertFalse(ProviderProductEntity.objects.exists())

    def test_september_player_cards_require_matching_native_identity_and_pointer(self):
        from datetime import datetime, timezone as dt_timezone
        from provider_data.archive_projection import project_archive_entities
        from provider_data.product_delivery import identity_hash, data_sha256

        fixture_id = self.matches["current"][1]
        receipt = self.fixture_receipt(fixture_id)
        project_archive_entities(receipt, {"response": [{
            "team": {"id": 451},
            "startXI": [{"player": {"id": 990, "name": "Real Native"}}],
        }]})
        page = export_provider_batch(after_id=0)
        player = next(row for row in page["rows"] if row["entity_type"] == "player")
        player["observed_at"] = datetime(
            2026, 9, 15, tzinfo=dt_timezone.utc
        ).isoformat()
        # The documented source-native card shape is admissible in isolation.
        single = copy.deepcopy(page)
        single["rows"] = [player]
        single["through_id"] = player["source_observation_id"]
        single["skipped_count"] = 0
        self.assertEqual(import_provider_batch(single)["created"], 1)

        for tamper in ("pointer", "identity", "missing_fixture"):
            altered = copy.deepcopy(single)
            row = altered["rows"][0]
            if tamper == "pointer":
                row["source_pointer"] = "/unverified/foreign"
            elif tamper == "identity":
                row["data"]["player"]["id"] = 991
            else:
                row["data"].pop("fixture_id")
            row["identity_hash"] = identity_hash(
                row["provider_slug"], row["entity_type"], row["external_id"],
                row["source_endpoint"], data=row["data"],
            )
            row["data_sha256"] = data_sha256(row["data"])
            with self.subTest(tamper=tamper):
                with self.assertRaisesRegex(RuntimeError, "predates October 1"):
                    import_provider_batch(altered)

    def test_fixture_player_injection_mismatched_param_is_never_published(self):
        receipt = self.fixture_receipt(self.matches["current"][1])
        parent = ProviderArchiveEntityObservation.objects.create(
            provider=self.provider, receipt=receipt,
            entity_type="match_lineups", external_id="88001",
            source_pointer="/response", observed_at=timezone.now(),
            data={"fixture_id": 88002, "response": [{
                "team": {"id": 451}, "startXI": [
                    {"player": {"id": 991, "name": "Wrong Fixture"}},
                ],
            }]},
        )
        from provider_data.archive_projection import project_fixture_player_cards
        self.assertEqual(project_fixture_player_cards(parent), 0)
        self.assertEqual(
            ProviderArchiveEntityObservation.objects.filter(
                receipt=receipt, entity_type="player",
            ).count(), 0
        )


class ProductTwoSeasonPublicationTests(TestCase):
    """Never publish old per-match details; never lose career or cursor."""

    @classmethod
    def setUpTestData(cls):
        from datetime import timedelta
        from football.models import Match, Season, Tournament
        from provider_data.models import ProviderMatchLink

        cls.now = timezone.now()
        cls.provider = Provider.objects.create(
            slug="api_football", name="API-Football"
        )
        cls.tournaments = {}
        cls.fixtures = {}

        for style in ("european", "calendar"):
            tournament = Tournament.objects.create(name=style + " League")
            cls.tournaments[style] = tournament
            for age, days_ago, label in (
                ("older", 850, "2024/25" if style == "european" else "2024"),
                ("previous", 400, "2025/26" if style == "european" else "2025"),
                ("current", 30, "2026/27" if style == "european" else "2026"),
            ):
                season = Season.objects.create(tournament=tournament, name=label)
                home = Team.objects.create(name=style + age + " home")
                away = Team.objects.create(name=style + age + " away")
                match = Match.objects.create(
                    home_team=home, away_team=away, tournament=tournament,
                    season=season, start_timestamp=cls.now - timedelta(days=days_ago),
                    status="finished",
                )
                native_id = str(match.pk + 50000)
                ProviderMatchLink.objects.create(
                    provider=cls.provider, match=match,
                    external_match_id=native_id,
                    is_verified=True, is_safe=True,
                )
                cls.fixtures[style, age] = (match, native_id)

    def add_archive(self, kind, external_id, *, data=None, endpoint=None):
        endpoint = endpoint or ("/fixtures/events" if kind == "match_event"
                                else "/players" if kind == "player"
                                else "/leagues")
        n = ProviderArchiveTask.objects.count() + 1
        task = ProviderArchiveTask.objects.create(
            provider=self.provider, endpoint=endpoint,
            params={"fixture": external_id} if kind == "match_event" else {},
            request_hash=("%064x" % n),
        )
        receipt = ProviderArchiveReceipt.objects.create(
            provider=self.provider, task=task, endpoint=endpoint,
            http_status=200, raw_sha256="a" * 64,
        )
        return ProviderArchiveEntityObservation.objects.create(
            provider=self.provider, receipt=receipt, entity_type=kind,
            external_id=str(external_id), observed_at=self.now,
            source_pointer="/response/0",
            data=data or (
                {"fixture_id": int(external_id),
                 "response": [{"type": "Goal"}]}
                if kind == "match_event" else
                {"player": {"id": int(external_id), "name": "Past Player"},
                 "statistics": [{"league": {"id": 1, "season": 2014},
                                 "team": {"id": 3}}]}
            ),
        )

    def test_seasons_scoped_per_competition_player_history_kept(self):
        for style in ("european", "calendar"):
            for age in ("older", "previous", "current"):
                _, native_id = self.fixtures[style, age]
                self.add_archive("match_event", native_id)
        # A historical player stat observation and league history must survive.
        historic_player = self.add_archive("player", 701)
        historic_league = self.add_archive(
            "league", 300,
            data={"league": {"id": 300}, "seasons": [2012, 2013, 2014]}
        )
        page = export_provider_batch(after_id=0)
        self.assertEqual(page["skipped_count"], 2)
        self.assertEqual(len(page["rows"]), 6)
        self.assertFalse(page["has_more"])
        self.assertEqual(page["through_id"], historic_league.pk)
        kept = {(r["entity_type"], r["external_id"]) for r in page["rows"]}
        self.assertIn(("player", "701"), kept)
        self.assertIn(("league", "300"), kept)
        for style in ("european", "calendar"):
            self.assertNotIn(("match_event", self.fixtures[style, "older"][1]), kept)
            self.assertIn(("match_event", self.fixtures[style, "previous"][1]), kept)
            self.assertIn(("match_event", self.fixtures[style, "current"][1]), kept)
        self.assertEqual(import_provider_batch(page)["created"], 6)
        self.assertEqual(ProviderProductEntity.objects.count(), 6)

    def test_skipped_only_page_remote_acknowledgement_and_cursor(self):
        _, old_id = self.fixtures["european", "older"]
        _, new_id = self.fixtures["european", "current"]
        old = self.add_archive("match_event", old_id)
        fresh = self.add_archive("match_event", new_id)

        skipped = export_provider_batch(after_id=0, limit=1)
        self.assertEqual(skipped["rows"], [])
        self.assertEqual(skipped["skipped_count"], 1)
        self.assertEqual(skipped["through_id"], old.pk)
        self.assertTrue(skipped["has_more"])
        self.assertEqual(import_provider_batch(skipped)["created"], 0)
        self.assertFalse(ProviderProductEntity.objects.exists())
        self.assertEqual(import_provider_batch(skipped)["through_id"], old.pk)

        next_page = export_provider_batch(after_id=skipped["through_id"], limit=1)
        self.assertEqual(next_page["skipped_count"], 0)
        self.assertEqual(next_page["rows"][0]["source_observation_id"], fresh.pk)
        self.assertEqual(import_provider_batch(next_page)["created"], 1)

    def test_filtered_tail_advances_cursor_and_does_not_block_next_batch(self):
        _, current_id = self.fixtures["calendar", "current"]
        _, old_id = self.fixtures["calendar", "older"]
        recent = self.add_archive("match_event", current_id)
        old = self.add_archive("match_event", old_id)
        page = export_provider_batch(after_id=0, limit=2)
        self.assertEqual(len(page["rows"]), 1)
        self.assertEqual(page["skipped_count"], 1)
        self.assertEqual(page["rows"][0]["source_observation_id"], recent.pk)
        self.assertEqual(page["through_id"], old.pk)
        self.assertEqual(import_provider_batch(page)["created"], 1)
        self.assertEqual(export_provider_batch(after_id=old.pk)["rows"], [])

    def test_unverified_match_not_exported_but_other_entities_survive(self):
        old = self.add_archive("match_event", 999999)
        person = self.add_archive("player", 701)
        page = export_provider_batch(after_id=0)
        self.assertEqual(page["skipped_count"], 1)
        self.assertEqual(len(page["rows"]), 1)
        self.assertEqual(page["through_id"], person.pk)
        self.assertEqual(page["rows"][0]["entity_type"], "player")

    def test_invalid_skip_count_and_false_cursor_advance_rejected(self):
        self.add_archive("player", 701)
        page = export_provider_batch(after_id=0)
        for bad in (-1, 301, "1", True):
            altered = copy.deepcopy(page)
            altered["skipped_count"] = bad
            with self.assertRaises(RuntimeError):
                import_provider_batch(altered)
        altered = copy.deepcopy(page)
        altered["rows"] = []
        altered["through_id"] = page["through_id"]
        altered["skipped_count"] = 0
        with self.assertRaises(RuntimeError):
            import_provider_batch(altered)

    def test_upcoming_season_displaces_oldest_when_kickoff_is_near(self):
        from datetime import timedelta
        from football.models import Match, Season, Tournament
        from provider_data.models import ProviderMatchLink

        tournament = self.tournaments["european"]
        coming = Season.objects.create(tournament=tournament, name="2027/28")
        home = Team.objects.create(name="Coming home")
        away = Team.objects.create(name="Coming away")
        match = Match.objects.create(
            home_team=home, away_team=away, tournament=tournament,
            season=coming, start_timestamp=self.now + timedelta(days=12),
            status="scheduled",
        )
        forthcoming_id = str(match.pk + 50000)
        ProviderMatchLink.objects.create(
            provider=self.provider, match=match,
            external_match_id=forthcoming_id, is_verified=True, is_safe=True,
        )
        for kind, native_id in (
            ("upcoming", forthcoming_id),
            ("current", self.fixtures["european", "current"][1]),
            ("previous", self.fixtures["european", "previous"][1]),
        ):
            self.add_archive("match_event", native_id)
        section = export_provider_batch(after_id=0)
        self.assertEqual(section["skipped_count"], 1)
        self.assertEqual(
            {row["external_id"] for row in section["rows"]},
            {forthcoming_id, self.fixtures["european", "current"][1]},
        )

    def test_inactive_competition_has_no_public_match_season(self):
        from datetime import timedelta
        from football.models import Match
        _, native_id = self.fixtures["european", "current"]
        match = self.fixtures["european", "current"][0]
        Match.objects.filter(pk=match.pk).update(
            start_timestamp=self.now - timedelta(days=1200)
        )
        archive = self.add_archive("match_event", native_id)
        page = export_provider_batch(after_id=0)
        self.assertEqual(page["rows"], [])
        self.assertEqual(page["skipped_count"], 1)
        self.assertEqual(page["through_id"], archive.pk)

