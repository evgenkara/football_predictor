"""M2: durable offline API archive resume and bounded odds identity SQL fanout."""
from datetime import timedelta
import gzip
import hashlib
import json
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from football.models import Match, Season, Team, Tournament
from provider_data.archive_models import (
    ProviderArchiveTask, ProviderArchiveReceipt,
    ProviderArchiveEntityObservation,
)
from provider_data.management.commands.materialize_free_soccer_odds import (
    cached_verified_links, verified_match, run_once,
)
from provider_data.models import Provider, ProviderMatchLink, ProviderRawSnapshot


class M2ArchiveCheckpointTests(TestCase):
    def setUp(self):
        self.provider = Provider.objects.create(
            slug="api_football", name="API Football", is_enabled=True,
        )
        self.task = ProviderArchiveTask.objects.create(
            provider=self.provider, endpoint="/fixtures/statistics",
            request_hash="a" * 64,
        )

    def receipt(self, fixture, response):
        blob = json.dumps({"response": response}).encode("utf-8")
        return ProviderArchiveReceipt.objects.create(
            provider=self.provider, task=self.task,
            endpoint="/fixtures/statistics", params={"fixture": fixture},
            observed_at=timezone.now(), http_status=200,
            payload_json_valid=True, raw_body_gzip=gzip.compress(blob),
            raw_body_size=len(blob), raw_sha256=hashlib.sha256(blob).hexdigest(),
        )

    def test_success_checkpoint_skips_empty_receipts_and_resumes_useful_data(self):
        first = self.receipt(101, [])
        second = self.receipt(102, [])
        third = self.receipt(103, [
            {"team": {"id": 19},
             "statistics": [{"type": "Total Shots", "value": 7}]},
        ])
        with TemporaryDirectory() as tmp:
            file = Path(tmp) / "fixture_archive.json"
            output = StringIO()
            with patch("requests.sessions.Session.request",
                       side_effect=AssertionError("no paid HTTP")):
                call_command(
                    "reindex_fixture_archive_details", apply=True,
                    max_receipts=2, checkpoint_file=str(file), stdout=output,
                )
                self.assertIn("processed=2 projected=0", output.getvalue())
                self.assertEqual(json.loads(file.read_text())["after_id"], second.pk)

                output = StringIO()
                call_command(
                    "reindex_fixture_archive_details", apply=True,
                    max_receipts=2, checkpoint_file=str(file), stdout=output,
                )
                self.assertIn("processed=1 projected=1", output.getvalue())
                self.assertEqual(json.loads(file.read_text())["after_id"], third.pk)
                self.assertEqual(
                    ProviderArchiveEntityObservation.objects.filter(
                        receipt=third, entity_type="match_statistics",
                        source_pointer="/response", external_id="103",
                    ).count(), 1,
                )

                output = StringIO()
                call_command(
                    "reindex_fixture_archive_details", apply=True,
                    max_receipts=2, checkpoint_file=str(file), stdout=output,
                )
                self.assertIn("processed=0", output.getvalue())
                self.assertEqual(
                    ProviderArchiveEntityObservation.objects.filter(
                        receipt=third, entity_type="match_statistics",
                    ).count(), 1,
                )
        self.assertLess(first.pk, third.pk)

    def test_preview_has_no_checkpoint_and_corrupt_state_is_rejected(self):
        self.receipt(101, [])
        with TemporaryDirectory() as tmp:
            file = Path(tmp) / "fixture_archive.json"
            call_command(
                "reindex_fixture_archive_details",
                checkpoint_file=str(file), max_receipts=1,
                stdout=StringIO(),
            )
            self.assertFalse(file.exists())
            file.write_text('{"version":1,"after_id":-4}')
            with self.assertRaisesRegex(CommandError, "Invalid archive checkpoint cursor"):
                call_command(
                    "reindex_fixture_archive_details", apply=True,
                    checkpoint_file=str(file), max_receipts=1,
                    stdout=StringIO(),
                )

    def test_decode_error_does_not_ack_any_cursor(self):
        self.receipt(101, [])
        bad = self.receipt(102, [])
        bad.raw_body_gzip = b"not gzip"
        bad.save(update_fields=["raw_body_gzip"])
        with TemporaryDirectory() as tmp:
            file = Path(tmp) / "fixture_archive.json"
            with self.assertRaisesRegex(CommandError, "RAW decode failure"):
                call_command(
                    "reindex_fixture_archive_details", apply=True,
                    max_receipts=2, checkpoint_file=str(file),
                    stdout=StringIO(),
                )
            self.assertFalse(file.exists())


class M2OddsIdentityCacheTests(TestCase):
    def setUp(self):
        self.now = timezone.now().replace(microsecond=0)
        league = Tournament.objects.create(name="Cache league")
        season = Season.objects.create(tournament=league, name="2026")
        home = Team.objects.create(name="Real Home")
        away = Team.objects.create(name="Real Away")
        self.match = Match.objects.create(
            tournament=league, season=season, home_team=home,
            away_team=away, home_score=0, away_score=0,
            status="scheduled",
            start_timestamp=self.now + timedelta(days=1),
        )
        self.provider = Provider.objects.create(
            slug="propline", name="Propline", is_enabled=True,
        )
        ProviderMatchLink.objects.create(
            provider=self.provider, match=self.match,
            external_match_id="native-501", is_safe=True, is_verified=True,
            source_kickoff=self.match.start_timestamp,
            external_home_name=home.name, external_away_name=away.name,
            evidence={
                "verified_rule":
                    "free_soccer_two_independent_sources_exact_fixture_v1",
            },
        )
        self.row = {
            "id": "native-501",
            "commence_time": self.match.start_timestamp.isoformat(),
            "home_team": home.name,
            "away_team": away.name,
            "bookmakers": [],
        }

    def test_prefetch_is_one_sql_query_and_retains_exact_proof(self):
        rows = [dict(self.row) for _ in range(80)]
        rows.append({
            **self.row, "id": "unknown",
        })
        with CaptureQueriesContext(connection) as captured:
            links = cached_verified_links(self.provider.pk, rows)
            found = [
                verified_match(self.provider.pk, row, cached_links=links)
                for row in rows
            ]
        link_queries = [
            q for q in captured.captured_queries
            if "provider_data_providermatchlink" in q["sql"].lower()
        ]
        self.assertEqual(len(link_queries), 1)
        self.assertTrue(all(match == self.match for match in found[:-1]))
        self.assertIsNone(found[-1])
        self.assertEqual(verified_match(self.provider.pk, self.row), self.match)
        self.assertIsNone(verified_match(self.provider.pk, {
            **self.row, "away_team": "Wrong Away",
        }, cached_links=links))
        self.assertIsNone(verified_match(self.provider.pk, {
            **self.row,
            "commence_time": (self.match.start_timestamp + timedelta(minutes=5)).isoformat(),
        }, cached_links=links))

    def test_snapshot_batch_uses_cached_native_links_not_per_event_db_queries(self):
        ProviderRawSnapshot.objects.create(
            provider=self.provider, capability="odds",
            semantic_status="success", fetched_at=self.now,
            payload={"data": [dict(self.row) for _ in range(75)]},
        )
        with patch("requests.sessions.Session.request",
                   side_effect=AssertionError("no provider HTTP")):
            with CaptureQueriesContext(connection) as captured:
                report = run_once(
                    provider_slug="propline", apply=False, limit=10,
                )
        self.assertEqual(report["snapshots"], 1)
        self.assertEqual(report["matched_events"], 75)
        self.assertEqual(report["http"], 0)
        query_count = sum(
            "provider_data_providermatchlink" in q["sql"].lower()
            for q in captured.captured_queries
        )
        self.assertEqual(query_count, 1)
