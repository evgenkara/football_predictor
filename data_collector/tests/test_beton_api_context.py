from __future__ import annotations

import json
import tempfile
from datetime import date, datetime, timezone
from pathlib import Path

from django.test import TestCase

from data_collector.beton_altenar.api_context import (
    ApiContextStatus,
    build_snapshot_api_context,
    fixtures_from_api_context,
    load_snapshot_api_context,
    manifest_sha256,
)
from data_collector.beton_altenar.longitudinal import load_snapshot
from data_collector.beton_altenar.snapshot_store import BetonSnapshotStore
from football.models import (
    ExternalMatchId,
    ExternalProvider,
    ExternalTeamId,
    ExternalTournamentId,
    Match,
    Season,
    Team,
    Tournament,
)


class BetonApiContextTests(TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.root = Path(self.tempdir.name)
        self.captured_at = datetime(2026, 9, 29, 8, 0, tzinfo=timezone.utc)
        tournament = Tournament.objects.create(name="Frozen League", country_code="UA")
        season = Season.objects.create(tournament=tournament, name="2026")
        home = Team.objects.create(name="Capture Home", short_name="C Home")
        away = Team.objects.create(name="Capture Away", short_name="C Away")
        self.match = Match.objects.create(
            home_team=home,
            away_team=away,
            tournament=tournament,
            season=season,
            start_timestamp=datetime(2026, 9, 29, 12, 0, tzinfo=timezone.utc),
            status="scheduled",
            raw_data={"api_football": {
                "teams": {
                    "home": {"id": 101, "name": "Provider Home"},
                    "away": {"id": 202, "name": "Provider Away"},
                },
                "league": {"id": 55, "name": "Provider League", "season": 2026},
            }},
        )
        ExternalMatchId.objects.create(
            match=self.match, provider=ExternalProvider.API_FOOTBALL, external_id="1502620"
        )
        ExternalTeamId.objects.create(
            team=home, provider=ExternalProvider.API_FOOTBALL, external_id="101"
        )
        ExternalTeamId.objects.create(
            team=away, provider=ExternalProvider.API_FOOTBALL, external_id="202"
        )
        ExternalTournamentId.objects.create(
            tournament=tournament, provider=ExternalProvider.API_FOOTBALL, external_id="55"
        )

    def _draft(self):
        return build_snapshot_api_context(
            local_date=date(2026, 9, 29), scope="tomorrow", culture="en-GB",
            timezone_name="Europe/Kiev", manifest_captured_at=self.captured_at,
        )

    def _store(self, draft=None):
        return BetonSnapshotStore(self.root).store(
            {"events": [], "markets": [], "odds": []},
            captured_at=datetime(2026, 9, 29, 8, 0, 2, tzinfo=timezone.utc),
            local_date=date(2026, 9, 29), scope="tomorrow", culture="en-GB",
            timezone_name="Europe/Kiev", http_status=200, request_params={},
            endpoint_type="tomorrow", api_context=draft or self._draft(),
        )

    def test_match_1502620_replays_immutable_capture_time_identity_and_universe(self):
        snapshot = self._store()
        context_before = load_snapshot_api_context(snapshot.metadata_path)
        frozen = context_before.fixtures[0]
        self.assertEqual(frozen["api_fixture_id"], "1502620")
        self.assertEqual(frozen["canonical_home_name"], "Capture Home")
        self.assertEqual(frozen["raw_home_name"], "Provider Home")
        self.assertEqual(frozen["side_consistency_classification"], "CONSISTENT")
        self.assertTrue(frozen["direction_safe"])
        self.assertTrue(frozen["magicscore_model_universe"])
        self.assertEqual(frozen["status"], "scheduled")

        original_home = self.match.home_team
        original_away = self.match.away_team
        self.match.home_team = original_away
        self.match.away_team = original_home
        self.match.status = "finished"
        self.match.start_timestamp = datetime(2030, 1, 1, tzinfo=timezone.utc)
        self.match.raw_data = {"api_football": {"teams": {
            "home": {"id": 999, "name": "Mutated Home"},
            "away": {"id": 888, "name": "Mutated Away"},
        }}}
        self.match.save()

        replay = load_snapshot_api_context(snapshot.metadata_path)
        fixtures = fixtures_from_api_context(replay)
        self.assertEqual(replay.status, ApiContextStatus.AVAILABLE_VALID)
        self.assertEqual(len(replay.fixtures), 1)
        self.assertEqual(fixtures[0].home_name, "Capture Home")
        self.assertEqual(fixtures[0].away_name, "Capture Away")
        self.assertEqual(
            fixtures[0].kickoff,
            datetime(2026, 9, 29, 12, 0, tzinfo=timezone.utc),
        )
        self.assertEqual(replay.fixtures[0]["raw_home_name"], "Provider Home")
        self.assertEqual(replay.fixtures[0]["raw_away_name"], "Provider Away")
        self.assertEqual(replay.fixtures[0]["status"], "scheduled")
        self.assertTrue(replay.fixtures[0]["magicscore_model_universe"])

    def test_manifest_and_beton_hashes_are_independent(self):
        snapshot = self._store()
        metadata = json.loads(snapshot.metadata_path.read_text(encoding="utf-8"))
        original_payload_hash = metadata["sha256"]
        context_path = snapshot.metadata_path.with_name(metadata["api_context_filename"])
        manifest = json.loads(context_path.read_text(encoding="utf-8"))
        manifest["fixtures"][0]["status"] = "tampered"
        context_path.write_text(json.dumps(manifest), encoding="utf-8")

        loaded = load_snapshot_api_context(snapshot.metadata_path)
        self.assertEqual(loaded.status, ApiContextStatus.HASH_MISMATCH)
        self.assertEqual(metadata["sha256"], original_payload_hash)
        self.assertTrue(BetonSnapshotStore.verify(snapshot))

    def test_beton_payload_tamper_does_not_change_manifest_hash_result(self):
        snapshot = self._store()
        snapshot.payload_path.write_text("{}\n", encoding="utf-8")
        context = load_snapshot_api_context(snapshot.metadata_path)
        self.assertEqual(context.status, ApiContextStatus.AVAILABLE_VALID)
        self.assertFalse(BetonSnapshotStore.verify(snapshot))
        with self.assertRaisesMessage(ValueError, "Snapshot SHA256 mismatch"):
            load_snapshot(snapshot.metadata_path)

    def test_legacy_snapshot_is_explicit_and_never_backfilled(self):
        snapshot = BetonSnapshotStore(self.root).store(
            {"events": [], "markets": [], "odds": []},
            captured_at=self.captured_at, local_date=date(2026, 9, 29),
            scope="today", culture="en-GB", timezone_name="Europe/Kiev",
            http_status=200, request_params={}, endpoint_type="today",
        )
        context = load_snapshot_api_context(snapshot.metadata_path)
        self.assertEqual(context.status, ApiContextStatus.MISSING_LEGACY)
        self.assertEqual(context.reason, "LEGACY_CONTEXT_MISSING")
        self.assertFalse(list(self.root.rglob("*.api_context.json")))

    def test_unsupported_schema_and_invalid_structure_have_explicit_states(self):
        snapshot = self._store()
        metadata = json.loads(snapshot.metadata_path.read_text(encoding="utf-8"))
        context_path = snapshot.metadata_path.with_name(metadata["api_context_filename"])
        manifest = json.loads(context_path.read_text(encoding="utf-8"))
        manifest["schema_version"] = "beton_api_context_v999"
        manifest["manifest_sha256"] = manifest_sha256(manifest)
        metadata["api_context_schema_version"] = "beton_api_context_v999"
        metadata["api_context_sha256"] = manifest["manifest_sha256"]
        context_path.write_text(json.dumps(manifest), encoding="utf-8")
        snapshot.metadata_path.write_text(json.dumps(metadata), encoding="utf-8")
        self.assertEqual(
            load_snapshot_api_context(snapshot.metadata_path).status,
            ApiContextStatus.SCHEMA_UNSUPPORTED,
        )

        manifest["schema_version"] = "beton_api_context_v1"
        metadata["api_context_schema_version"] = "beton_api_context_v1"
        manifest.pop("fixtures")
        manifest["manifest_sha256"] = manifest_sha256(manifest)
        metadata["api_context_sha256"] = manifest["manifest_sha256"]
        context_path.write_text(json.dumps(manifest), encoding="utf-8")
        snapshot.metadata_path.write_text(json.dumps(metadata), encoding="utf-8")
        self.assertEqual(
            load_snapshot_api_context(snapshot.metadata_path).status,
            ApiContextStatus.INVALID,
        )
