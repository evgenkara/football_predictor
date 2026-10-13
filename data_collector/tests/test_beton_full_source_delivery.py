"""One offline regression gate for existing immutable BETON/Altenar history."""
from __future__ import annotations

import json
import tempfile
from datetime import date, datetime, timezone
from io import StringIO
from pathlib import Path

from django.core.management import call_command
from django.test import TestCase

from data_collector.beton_altenar.snapshot_store import BetonSnapshotStore
from data_collector.beton_altenar.longitudinal import load_snapshot
from data_collector.management.commands.normalize_beton_altenar_history import (
    prepare, shadow_quotes, NORMALIZER_VERSION, SHADOW_LABEL,
)
from football.models import Match, Season, Team, Tournament
from predictions.models import CanonicalOddsQuote


UTC = timezone.utc
SAMPLE = (Path(__file__).parent / "fixtures" / "beton_altenar_sample.json")


class BetonNormalizedHistoryTests(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "history"
        self.normalized = Path(self.tmp.name) / "normalized"
        self.raw = json.loads(SAMPLE.read_text(encoding="utf-8"))
        tournament = Tournament.objects.create(name="Premier League")
        season = Season.objects.create(tournament=tournament, name="2026")
        home = Team.objects.create(name="Dynamo Kyiv")
        away = Team.objects.create(name="Shakhtar Donetsk")
        self.match = Match.objects.create(
            home_team=home, away_team=away,
            tournament=tournament, season=season,
            start_timestamp=datetime(2026, 10, 4, 15, tzinfo=UTC),
            status="scheduled",
        )
        self.capture = datetime(2026, 10, 3, 18, tzinfo=UTC)
        stored = BetonSnapshotStore(self.root).store(
            self.raw, captured_at=self.capture,
            local_date=date(2026, 10, 4),
            scope="today", culture="en-GB",
            timezone_name="Europe/Kyiv", http_status=200,
            request_params={"sportId": 66},
            endpoint_type="today",
        )
        self.snapshot = load_snapshot(stored.metadata_path)

    def test_maximum_native_fields_and_unknown_markets_retained(self):
        from data_collector.management.commands.normalize_beton_altenar_history import (
            _fixture_candidates,
        )
        events, quotes, unresolved, _ = prepare(
            self.snapshot, _fixture_candidates(self.snapshot)
        )
        self.assertEqual(len(events), 4)
        target = next(r for r in events if r["event_id"] == "1001")
        self.assertEqual(target["canonical_match_id"], self.match.id)
        self.assertEqual(len(target["markets"]), 5)
        self.assertEqual(target["source_competitors"], ["101", "102"])
        unknown = next(r for r in events if r["event_id"] == "1004")
        self.assertEqual(unknown["markets"][0]["market_type"], "UNKNOWN:999")
        self.assertEqual(unknown["markets"][0]["selections"][0]["selection"],
                         "UNKNOWN:888")
        self.assertEqual(len(quotes), 10)  # 1X2 + totals + BTTS + double chance
        self.assertTrue(all(q.source_provenance["model_eligible"] is False
                            for q in quotes))

    def test_immutable_raw_ingest_idempotence_and_shadow_label(self):
        output = StringIO()
        call_command(
            "normalize_beton_altenar_history", apply=True,
            history_root=str(self.root),
            normalized_root=str(self.normalized), limit=2,
            stdout=output,
        )
        self.assertIn("HTTP=0", output.getvalue())
        self.assertEqual(
            CanonicalOddsQuote.objects.filter(provider="beton_altenar").count(),
            10,
        )
        quote = CanonicalOddsQuote.objects.filter(provider="beton_altenar").first()
        self.assertEqual(quote.snapshot_label, SHADOW_LABEL)
        self.assertEqual(quote.normalizer_version, NORMALIZER_VERSION)
        self.assertFalse(quote.source_provenance["model_eligible"])
        sidecars = list(self.normalized.glob("*.jsonl"))
        self.assertEqual(len(sidecars), 1)
        rows = [json.loads(x) for x in sidecars[0].read_text().splitlines()]
        self.assertEqual(len(rows), 5)  # 1 manifest plus ALL four events
        self.assertEqual(rows[0]["sha256"], self.snapshot.sha256)
        self.assertEqual(rows[-1]["markets"][0]["market_type"], "UNKNOWN:999")
        self.assertEqual(load_snapshot(self.snapshot.metadata_path).payload,
                         self.raw)
        call_command(
            "normalize_beton_altenar_history", apply=True,
            history_root=str(self.root),
            normalized_root=str(self.normalized),
            stdout=StringIO(),
        )
        self.assertEqual(
            CanonicalOddsQuote.objects.filter(provider="beton_altenar").count(),
            10,
        )

    def test_future_leakage_or_suspended_quote_never_published(self):
        from data_collector.beton_altenar.parser import BetonAltenarParser
        parsed = BetonAltenarParser().normalize_response(self.raw)
        event = parsed.events[0]
        self.assertFalse(shadow_quotes(
            event, self.match.id,
            captured_at=event.kickoff, key="never"
        ))
        inactive = json.loads(json.dumps(self.raw))
        for odd in inactive["odds"]:
            if odd["id"] == 301:
                odd["oddStatus"] = 7
        parsed = BetonAltenarParser().normalize_response(inactive)
        results = shadow_quotes(parsed.events[0], self.match.id,
                                captured_at=self.capture, key="never")
        self.assertFalse(any(x.market_family=="RESULT_1X2" for x in results))
