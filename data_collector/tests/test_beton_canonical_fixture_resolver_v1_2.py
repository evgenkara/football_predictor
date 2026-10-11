from __future__ import annotations

from datetime import datetime, timedelta, timezone

from django.test import SimpleTestCase

from data_collector.beton_altenar.canonical_fixture_resolver import (
    CanonicalFixtureResolver,
    CanonicalResolutionStatus,
    FixtureOrientation,
)
from data_collector.beton_altenar.matcher import FixtureCandidate
from data_collector.beton_altenar.types import NormalizedEvent


BASE = datetime(2026, 10, 1, 12, 0, tzinfo=timezone.utc)


def event(
    identifier,
    home,
    away,
    *,
    kickoff=BASE,
    country="Israel",
    champ="Liga Alef",
    champ_id="3077",
):
    return NormalizedEvent(
        source_event_id=str(identifier),
        source_ext_id=None,
        kickoff=kickoff,
        source_category_id="cat",
        source_champ_id=champ_id,
        home_source_competitor_id=f"{identifier}-h",
        away_source_competitor_id=f"{identifier}-a",
        home_name=home,
        away_name=away,
        source_event_status=0,
        raw_market_ids=(),
        markets=(),
        raw_competitor_ids=(
            f"{identifier}-h",
            f"{identifier}-a",
        ),
        raw_competitor_names=(home, away),
        source_category_name=country,
        source_category_iso=None,
        source_champ_name=champ,
        team_order_verified=True,
    )


def fixture(
    identifier,
    home,
    away,
    *,
    kickoff=BASE,
    country="Israel",
    league="Liga Alef",
    league_id="496",
):
    return FixtureCandidate(
        match_id=100000 + int(identifier),
        api_football_fixture_id=str(identifier),
        kickoff=kickoff,
        home_name=home,
        away_name=away,
        league_name=league,
        country_name=country,
        home_api_team_id=f"api-{identifier}-h",
        away_api_team_id=f"api-{identifier}-a",
        api_league_id=league_id,
    )


class CanonicalFixtureResolverV12Tests(SimpleTestCase):
    def test_exact_pair_matches_even_with_one_hour_kickoff_disagreement(self):
        row = CanonicalFixtureResolver().resolve(
            event(
                1,
                "Indonesia",
                "Bangladesh",
                kickoff=BASE + timedelta(hours=1),
                country="World",
                champ="FIFA ASEAN Cup",
            ),
            [
                fixture(
                    101,
                    "Indonesia",
                    "Bangladesh",
                    country="World",
                    league="FIFA Asean Cup",
                    league_id="1247",
                )
            ],
        )

        self.assertEqual(
            row.status,
            CanonicalResolutionStatus.MATCHED,
        )
        self.assertEqual(
            row.orientation,
            FixtureOrientation.DIRECT,
        )
        self.assertEqual(
            row.kickoff_delta_seconds,
            3600,
        )

    def test_two_hour_disagreement_does_not_destroy_identity(self):
        row = CanonicalFixtureResolver().resolve(
            event(
                2,
                "Maldives",
                "Lebanon",
                kickoff=BASE + timedelta(hours=2),
                country="World",
                champ="Int. Friendly Games",
            ),
            [
                fixture(
                    102,
                    "Maldives",
                    "Lebanon",
                    country="World",
                    league="Friendlies",
                    league_id="10",
                )
            ],
        )

        self.assertEqual(
            row.status,
            CanonicalResolutionStatus.MATCHED,
        )
        self.assertEqual(
            row.kickoff_delta_seconds,
            7200,
        )

    def test_swapped_provider_order_is_valid_identity(self):
        row = CanonicalFixtureResolver().resolve(
            event(
                3,
                "USA U20",
                "Brazil U20",
                country="World",
                champ="U20 Friendly Games",
            ),
            [
                fixture(
                    103,
                    "Brazil U20",
                    "USA U20",
                    country="World",
                    league="Friendlies",
                    league_id="10",
                )
            ],
        )

        self.assertEqual(
            row.status,
            CanonicalResolutionStatus.MATCHED,
        )
        self.assertEqual(
            row.orientation,
            FixtureOrientation.SWAPPED,
        )

    def test_club_designators_and_small_spelling_variants_match(self):
        row = CanonicalFixtureResolver().resolve(
            event(
                4,
                "El Mansurah",
                "FC Masar",
                country="Egypt",
                champ="2nd Division",
                champ_id="3795",
            ),
            [
                fixture(
                    104,
                    "El Mansura",
                    "Masar",
                    country="Egypt",
                    league="Second League",
                    league_id="887",
                )
            ],
        )

        self.assertEqual(
            row.status,
            CanonicalResolutionStatus.MATCHED,
        )
        self.assertEqual(
            row.orientation,
            FixtureOrientation.DIRECT,
        )

    def test_women_to_senior_is_fail_closed(self):
        row = CanonicalFixtureResolver().resolve(
            event(
                5,
                "Alpha Women",
                "Beta Women",
                country="England",
                champ="Women League",
            ),
            [
                fixture(
                    105,
                    "Alpha",
                    "Beta",
                    country="England",
                    league="Premier League",
                )
            ],
        )

        self.assertEqual(
            row.status,
            CanonicalResolutionStatus.UNMATCHED,
        )
        self.assertIn(
            "STRUCTURAL",
            row.reason,
        )

    def test_explicit_country_conflict_is_fail_closed(self):
        row = CanonicalFixtureResolver().resolve(
            event(
                6,
                "Alpha",
                "Beta",
                country="Guatemala",
                champ="Primera Division",
            ),
            [
                fixture(
                    106,
                    "Alpha",
                    "Beta",
                    country="Chile",
                    league="Primera B",
                )
            ],
        )

        self.assertEqual(
            row.status,
            CanonicalResolutionStatus.UNMATCHED,
        )
        self.assertIn(
            "COUNTRY_CONFLICT",
            row.reason,
        )

    def test_multiple_equally_plausible_api_fixtures_go_to_review(self):
        source = event(
            7,
            "Alpha",
            "Beta",
            country="World",
            champ="Club Friendly Games",
        )

        fixtures = [
            fixture(
                107,
                "Alpha",
                "Beta",
                country="World",
                league="Friendlies Clubs",
            ),
            fixture(
                108,
                "Alpha",
                "Beta",
                country="World",
                league="Friendlies Clubs",
            ),
        ]

        row = CanonicalFixtureResolver().resolve(
            source,
            fixtures,
        )

        self.assertEqual(
            row.status,
            CanonicalResolutionStatus.REVIEW,
        )
        self.assertEqual(
            row.reason,
            "MULTIPLE_PLAUSIBLE_CANONICAL_FIXTURES",
        )

    def test_two_beton_events_cannot_claim_same_api_fixture(self):
        target = fixture(
            109,
            "Alpha",
            "Beta",
            country="World",
            league="Friendlies Clubs",
        )

        rows = CanonicalFixtureResolver().resolve_all(
            [
                event(
                    8,
                    "Alpha",
                    "Beta",
                    country="World",
                    champ="Club Friendly Games",
                ),
                event(
                    9,
                    "Alpha",
                    "Beta",
                    country="World",
                    champ="Club Friendly Games",
                ),
            ],
            [target],
        )

        self.assertEqual(
            [row.status for row in rows],
            [
                CanonicalResolutionStatus.REVIEW,
                CanonicalResolutionStatus.REVIEW,
            ],
        )
        self.assertTrue(all(
            row.reason
            == "MULTIPLE_BETON_EVENTS_FOR_CANONICAL_FIXTURE"
            for row in rows
        ))

    def test_competition_youth_label_does_not_override_senior_team_pair(self):
        row = CanonicalFixtureResolver().resolve(
            event(
                11,
                "Alpha",
                "Beta",
                country="World",
                champ="U20 Friendly Games",
            ),
            [
                fixture(
                    111,
                    "Alpha",
                    "Beta",
                    country="World",
                    league="Friendlies",
                )
            ],
        )

        self.assertEqual(
            row.status,
            CanonicalResolutionStatus.UNMATCHED,
        )
        self.assertIn(
            "COMPETITION_STRUCTURE_CONFLICT",
            row.reason,
        )

    def test_more_than_six_hours_is_not_silently_attached(self):
        row = CanonicalFixtureResolver().resolve(
            event(
                10,
                "Alpha",
                "Beta",
                kickoff=BASE + timedelta(hours=7),
                country="World",
                champ="Friendlies",
            ),
            [
                fixture(
                    110,
                    "Alpha",
                    "Beta",
                    country="World",
                    league="Friendlies",
                )
            ],
        )

        self.assertEqual(
            row.status,
            CanonicalResolutionStatus.UNMATCHED,
        )
        self.assertEqual(
            row.reason,
            "NO_CANONICAL_FIXTURE_IN_CANDIDATE_HORIZON",
        )
