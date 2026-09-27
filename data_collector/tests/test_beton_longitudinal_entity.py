from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from django.test import SimpleTestCase

from data_collector.beton_altenar.longitudinal import (
    HistoricalSnapshot,
)
from data_collector.beton_altenar.longitudinal_entity import (
    TeamEvidenceType,
    TeamMappingObservation,
    aggregate_team_mapping_evidence,
    proposed_alias_observations,
    safe_mapping_observations,
)
from data_collector.beton_altenar.matcher import MatchClassification


def make_snapshot(
    *,
    day=date(2026, 9, 27),
    sha="a" * 64,
    hour=10,
):
    return HistoricalSnapshot(
        payload_path=Path("payload.json"),
        metadata_path=Path("payload.meta.json"),
        captured_at=datetime(
            day.year,
            day.month,
            day.day,
            hour,
            tzinfo=timezone.utc,
        ),
        local_date=day,
        scope="today",
        culture="en-GB",
        sha256=sha,
        event_count=1,
        market_count=1,
        odd_count=1,
        payload={},
    )


def observation(
    *,
    competitor="100",
    api_team="200",
    fixture="fixture-1",
    day=date(2026, 9, 27),
    sha="a" * 64,
    evidence=TeamEvidenceType.SAFE_MAPPING,
):
    return TeamMappingObservation(
        beton_competitor_id=competitor,
        api_team_id=api_team,
        evidence_type=evidence,
        fixture_key=fixture,
        local_date=day,
        snapshot_sha256=sha,
        captured_at=datetime(
            day.year,
            day.month,
            day.day,
            10,
            tzinfo=timezone.utc,
        ),
        beton_name="Source Team",
        api_name="API Team",
    )


class BetonLongitudinalEntityTests(SimpleTestCase):
    def test_single_safe_observation(self):
        rows = aggregate_team_mapping_evidence([
            observation()
        ])

        self.assertEqual(len(rows), 1)
        self.assertEqual(
            rows[0]["classification"],
            "SINGLE_OBSERVATION",
        )
        self.assertEqual(
            rows[0]["independent_support_count"],
            1,
        )

    def test_duplicate_observation_does_not_inflate_support(self):
        row = observation()

        rows = aggregate_team_mapping_evidence([
            row,
            row,
        ])

        self.assertEqual(
            rows[0]["safe_support_count"],
            1,
        )
        self.assertEqual(
            rows[0]["snapshot_count"],
            1,
        )

    def test_same_fixture_across_snapshots_is_not_independent(self):
        rows = aggregate_team_mapping_evidence([
            observation(
                sha="a" * 64,
            ),
            observation(
                sha="b" * 64,
            ),
        ])

        self.assertEqual(
            rows[0]["safe_support_count"],
            1,
        )
        self.assertEqual(
            rows[0]["safe_snapshot_count"],
            2,
        )
        self.assertEqual(
            rows[0]["classification"],
            "REPEATED_SAME_FIXTURE",
        )

    def test_two_distinct_fixtures_are_repeated_consistent(self):
        rows = aggregate_team_mapping_evidence([
            observation(fixture="fixture-1"),
            observation(
                fixture="fixture-2",
                sha="b" * 64,
            ),
        ])

        self.assertEqual(
            rows[0]["safe_support_count"],
            2,
        )
        self.assertEqual(
            rows[0]["classification"],
            "REPEATED_CONSISTENT",
        )

    def test_three_units_across_two_dates_are_strong(self):
        rows = aggregate_team_mapping_evidence([
            observation(
                fixture="fixture-1",
                day=date(2026, 9, 27),
                sha="a" * 64,
            ),
            observation(
                fixture="fixture-2",
                day=date(2026, 9, 28),
                sha="b" * 64,
            ),
            observation(
                fixture="fixture-3",
                day=date(2026, 9, 28),
                sha="c" * 64,
            ),
        ])

        self.assertEqual(
            rows[0]["safe_support_count"],
            3,
        )
        self.assertEqual(
            rows[0]["distinct_date_count"],
            2,
        )
        self.assertEqual(
            rows[0]["classification"],
            "STRONG_REPEATED_CANDIDATE",
        )

    def test_conflicting_api_team_ids_are_never_auto_selected(self):
        rows = aggregate_team_mapping_evidence([
            observation(
                api_team="200",
            ),
            observation(
                api_team="999",
                fixture="fixture-2",
                sha="b" * 64,
            ),
        ])

        self.assertEqual(len(rows), 2)
        self.assertTrue(
            all(
                row["classification"] == "CONFLICTING"
                for row in rows
            )
        )
        self.assertTrue(
            all(row["conflict_count"] == 1 for row in rows)
        )

    def test_proposed_alias_cannot_confirm_itself(self):
        rows = aggregate_team_mapping_evidence([
            observation(
                evidence=TeamEvidenceType.PROPOSED_ALIAS,
            ),
            observation(
                fixture="fixture-2",
                sha="b" * 64,
                evidence=TeamEvidenceType.PROPOSED_ALIAS,
            ),
        ])

        self.assertEqual(
            rows[0]["safe_support_count"],
            0,
        )
        self.assertEqual(
            rows[0]["proposed_alias_support_count"],
            2,
        )
        self.assertEqual(
            rows[0]["classification"],
            "PROPOSED_ONLY",
        )

    def test_proposed_alias_does_not_promote_single_safe_mapping(self):
        rows = aggregate_team_mapping_evidence([
            observation(),
            observation(
                fixture="fixture-2",
                sha="b" * 64,
                evidence=TeamEvidenceType.PROPOSED_ALIAS,
            ),
        ])

        self.assertEqual(
            rows[0]["safe_support_count"],
            1,
        )
        self.assertEqual(
            rows[0]["classification"],
            "SINGLE_OBSERVATION",
        )

    def test_safe_fixture_match_extracts_both_team_mappings(self):
        snapshot = make_snapshot()

        event = SimpleNamespace(
            source_event_id="event-1",
            home_source_competitor_id="11",
            away_source_competitor_id="22",
            home_name="Home Team",
            away_name="Away Team",
        )

        fixture = SimpleNamespace(
            match_id=123,
            api_football_fixture_id="456",
            home_api_team_id="111",
            away_api_team_id="222",
            home_name="Home Team",
            away_name="Away Team",
        )

        result = SimpleNamespace(
            classification=MatchClassification.MATCHED_HIGH_CONFIDENCE,
            event=event,
            fixture=fixture,
        )

        observations = safe_mapping_observations(
            snapshot,
            [result],
        )

        self.assertEqual(len(observations), 2)

        pairs = {
            (
                row.beton_competitor_id,
                row.api_team_id,
            )
            for row in observations
        }

        self.assertEqual(
            pairs,
            {
                ("11", "111"),
                ("22", "222"),
            },
        )

    def test_proposed_alias_uses_event_ids_but_remains_shadow(self):
        snapshot = make_snapshot()

        rows = proposed_alias_observations(
            snapshot,
            [
                {
                    "beton_competitor_id": "10",
                    "api_football_team_id": "20",
                    "beton_name": "BETON Team",
                    "api_football_name": "API Team",
                    "event_ids": ["event-a", "event-b"],
                }
            ],
        )

        self.assertEqual(len(rows), 2)
        self.assertTrue(
            all(
                row.evidence_type
                == TeamEvidenceType.PROPOSED_ALIAS
                for row in rows
            )
        )


class BetonLongitudinalTeamEvidenceSafetyTests(SimpleTestCase):
    def test_fixture_match_does_not_make_wrong_side_a_safe_team_mapping(self):
        snapshot = make_snapshot()

        event = SimpleNamespace(
            source_event_id="event-bad-side",
            home_source_competitor_id="111998",
            away_source_competitor_id="500",
            home_name="Alianza Atletico",
            away_name="Cienciano",
        )

        fixture = SimpleNamespace(
            match_id=999,
            api_football_fixture_id="9999",
            home_api_team_id="2544",
            away_api_team_id="600",
            home_name="Sport Boys",
            away_name="Cienciano",
        )

        result = SimpleNamespace(
            classification=MatchClassification.MATCHED_HIGH_CONFIDENCE,
            event=event,
            fixture=fixture,
        )

        observations = safe_mapping_observations(
            snapshot,
            [result],
        )

        pairs = {
            (
                row.beton_competitor_id,
                row.api_team_id,
            )
            for row in observations
        }

        self.assertNotIn(
            ("111998", "2544"),
            pairs,
        )

        # The independently exact side is still valid evidence.
        self.assertIn(
            ("500", "600"),
            pairs,
        )

    def test_safe_generic_variant_can_be_team_identity_evidence(self):
        snapshot = make_snapshot()

        event = SimpleNamespace(
            source_event_id="event-women",
            home_source_competitor_id="103862",
            away_source_competitor_id="2",
            home_name="Monterrey (W)",
            away_name="Puebla (W)",
        )

        fixture = SimpleNamespace(
            match_id=1000,
            api_football_fixture_id="10000",
            home_api_team_id="14879",
            away_api_team_id="14882",
            home_name="Monterrey W",
            away_name="Puebla W",
        )

        result = SimpleNamespace(
            classification=MatchClassification.MATCHED_HIGH_CONFIDENCE,
            event=event,
            fixture=fixture,
        )

        observations = safe_mapping_observations(
            snapshot,
            [result],
        )

        pairs = {
            (
                row.beton_competitor_id,
                row.api_team_id,
            )
            for row in observations
        }

        self.assertEqual(
            pairs,
            {
                ("103862", "14879"),
                ("2", "14882"),
            },
        )
