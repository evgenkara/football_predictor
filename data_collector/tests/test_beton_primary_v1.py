from __future__ import annotations

import tempfile
from dataclasses import replace
from datetime import date
from datetime import datetime, timedelta, timezone
from pathlib import Path

from django.test import SimpleTestCase

from data_collector.beton_altenar.identity_registry import (
    EvidenceRegistry,
    RegistryState,
)
from data_collector.beton_altenar.history_query import latest_snapshot_known_at
from data_collector.beton_altenar.longitudinal import HistoricalSnapshot
from data_collector.beton_altenar.market_context import (
    ProviderQuote,
    consensus,
    line_movement,
    no_vig_probabilities,
    quote_at_cutoff,
    select_primary_quote,
)


KICKOFF = datetime(2026, 10, 1, 18, tzinfo=timezone.utc)


def quote(provider="BETON", hours=6, prices=None):
    return ProviderQuote(
        provider=provider,
        fixture_id="100",
        market="1X2",
        captured_at=KICKOFF - timedelta(hours=hours),
        kickoff=KICKOFF,
        prices=prices or {"HOME": 2.0, "DRAW": 4.0, "AWAY": 4.0},
    )


class EvidenceRegistryTests(SimpleTestCase):
    def test_single_fuzzy_like_observation_remains_proposed(self):
        registry = EvidenceRegistry("team")
        row = registry.observe(
            "65986", "1957", seen_at=KICKOFF, fixture_id="1",
            opponent_id="2", competition_id="10", evidence="exact kickoff and normalized names",
        )
        self.assertEqual(row.state, RegistryState.PROPOSED)

    def test_three_distinct_fixtures_and_opponents_promote(self):
        registry = EvidenceRegistry("team")
        for index in range(3):
            row = registry.observe(
                "65986", "1957", seen_at=KICKOFF + timedelta(days=index),
                fixture_id=str(index), opponent_id=str(index + 20),
                competition_id="10", evidence=f"safe fixture {index}",
            )
        self.assertEqual(row.state, RegistryState.VERIFIED)
        self.assertEqual(registry.verified_target("65986"), "1957")

    def test_conflicting_target_fails_closed_and_survives_round_trip(self):
        registry = EvidenceRegistry("team")
        registry.observe("1", "10", seen_at=KICKOFF, fixture_id="1", opponent_id="20", evidence="a")
        row = registry.observe("1", "11", seen_at=KICKOFF, fixture_id="2", opponent_id="21", evidence="b")
        self.assertEqual(row.state, RegistryState.CONFLICT)
        self.assertIsNone(registry.verified_target("1"))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "registry.json"
            registry.save(path)
            loaded = EvidenceRegistry.load(path)
        self.assertEqual(loaded.counts()["CONFLICT"], 2)

    def test_competition_conflict_prevents_promotion(self):
        registry = EvidenceRegistry("team")
        row = registry.observe(
            "1", "10", seen_at=KICKOFF, fixture_id="1", opponent_id="20",
            competition_id="100", competition_compatible=False, evidence="competition conflict",
        )
        self.assertEqual(row.state, RegistryState.CONFLICT)


class MarketContextTests(SimpleTestCase):
    def test_beton_is_primary_only_when_complete(self):
        incomplete = quote("BETON", prices={"HOME": 2.0})
        api = quote("API_FOOTBALL", prices={"HOME": 2.1, "DRAW": 3.2, "AWAY": 3.4})
        selected, retained = select_primary_quote([api, incomplete])
        self.assertEqual(selected.provider, "API_FOOTBALL")
        self.assertEqual([row.provider for row in retained], ["API_FOOTBALL"])

    def test_beton_complete_market_precedes_both_fallbacks(self):
        selected, retained = select_primary_quote([
            quote("ODDSPAPI"), quote("API_FOOTBALL"), quote("BETON")
        ])
        self.assertEqual(selected.provider, "BETON")
        self.assertEqual(len(retained), 3)

    def test_no_vig_and_consensus_operate_in_probability_space(self):
        probabilities = no_vig_probabilities(quote().prices)
        self.assertAlmostEqual(sum(probabilities.values()), 1.0)
        result = consensus([quote("BETON"), quote("API_FOOTBALL", prices={
            "HOME": 2.2, "DRAW": 3.6, "AWAY": 3.8,
        })])
        self.assertEqual(result["source_count"], 2)
        self.assertGreaterEqual(result["max_disagreement"], 0)

    def test_cutoffs_never_use_future_quote(self):
        rows = [quote(hours=25), quote(hours=23), quote(hours=1)]
        self.assertEqual(quote_at_cutoff(rows, kickoff=KICKOFF, cutoff="T24").captured_at, rows[0].captured_at)
        self.assertEqual(quote_at_cutoff(rows, kickoff=KICKOFF, cutoff="T6").captured_at, rows[1].captured_at)
        future = ProviderQuote("BETON", "100", "1X2", KICKOFF + timedelta(seconds=1), KICKOFF, quote().prices)
        self.assertNotEqual(quote_at_cutoff(rows + [future], kickoff=KICKOFF, cutoff="CLOSE"), future)

    def test_line_movement_is_chronological_and_cutoff_safe(self):
        rows = [
            quote(hours=10),
            quote(hours=3, prices={"HOME": 1.8, "DRAW": 4.2, "AWAY": 4.5}),
            ProviderQuote("BETON", "100", "1X2", KICKOFF + timedelta(minutes=1), KICKOFF,
                          {"HOME": 1.5, "DRAW": 5.0, "AWAY": 6.0}),
        ]
        result = line_movement(rows, "HOME", as_of=KICKOFF)
        self.assertEqual(result["observation_count"], 2)
        self.assertEqual(result["elapsed_seconds"], 7 * 3600)


class PointInTimeHistoryTests(SimpleTestCase):
    def test_latest_query_never_reads_snapshot_from_future(self):
        base = HistoricalSnapshot(
            payload_path=Path("a.json"), metadata_path=Path("a.meta.json"),
            captured_at=KICKOFF - timedelta(hours=10), local_date=date(2026, 10, 1),
            scope="tomorrow", culture="en-GB", sha256="a", event_count=1,
            market_count=1, odd_count=3, payload={},
        )
        future = replace(base, captured_at=KICKOFF + timedelta(seconds=1), sha256="b")
        selected = latest_snapshot_known_at(
            [future, base], as_of=KICKOFF, target_date=date(2026, 10, 1), scope="tomorrow",
        )
        self.assertEqual(selected.sha256, "a")

    def test_point_in_time_query_requires_aware_timestamp(self):
        with self.assertRaises(ValueError):
            latest_snapshot_known_at([], as_of=datetime(2026, 10, 1), target_date=date(2026, 10, 1))
