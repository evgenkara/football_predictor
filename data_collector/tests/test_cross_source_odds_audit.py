"""Focused safety and canonical-comparison tests for the cross-source audit."""

from datetime import datetime, timezone
from decimal import Decimal
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.management import call_command
from django.db import connection
from django.test import SimpleTestCase, TestCase

from data_collector.api_football.fixture_consistency import (
    FixtureSideClassification,
    assess_fixture_side_consistency,
    is_direction_sensitive_market,
)
from data_collector.beton_altenar.matcher import (
    FixtureCandidate,
    MatchClassification,
)
from data_collector.beton_altenar.safe_resolution import resolve_safe_fixtures
from data_collector.beton_altenar.types import NormalizedEvent, NormalizedMarket, NormalizedSelection
from data_collector.management.commands.audit_cross_source_odds import (
    SOURCE_API,
    SOURCE_BETON,
    api_books_from_snapshot,
    beton_resolution_diagnostic,
    beton_books_from_matches,
    compare_books,
    make_complete_book,
    partition_api_books_by_direction_safety,
)
from football.models import (
    ExternalMatchId,
    ExternalProvider,
    ExternalTeamId,
    Match,
    Season,
    Team,
    Tournament,
)
from predictions.models import ApiFootballOddsSnapshot


UTC = timezone.utc
CAPTURED = datetime(2026, 9, 27, 12, tzinfo=UTC)


def side_match(*, raw_data):
    return SimpleNamespace(
        home_team_id=10,
        away_team_id=20,
        home_team=SimpleNamespace(name="Indonesia"),
        away_team=SimpleNamespace(name="Malaysia"),
        raw_data=raw_data,
    )


def book(*, source, line=None, captured_at=CAPTURED, prices=None):
    return make_complete_book(
        match_id=7,
        market_family="1X2" if line is None else "TOTALS",
        line=line,
        source=source,
        source_label=source,
        captured_at=captured_at,
        source_updated_at=None,
        prices=prices or {
            "HOME": Decimal("2.00"),
            "DRAW": Decimal("3.00"),
            "AWAY": Decimal("4.00"),
        },
    )


class CrossSourceMathTests(SimpleTestCase):
    def test_identical_canonical_and_raw_sides_are_direction_safe(self):
        result = assess_fixture_side_consistency(
            side_match(raw_data={"api_football": {"teams": {
                "home": {"id": 1571, "name": "Indonesia"},
                "away": {"id": 1538, "name": "Malaysia"},
            }}}),
            external_team_ids={10: "1571", 20: "1538"},
        )
        self.assertEqual(result.classification, FixtureSideClassification.CONSISTENT)
        self.assertTrue(result.is_direction_safe)

    def test_exact_reversed_raw_sides_are_direction_unsafe(self):
        result = assess_fixture_side_consistency(
            side_match(raw_data={"api_football": {"teams": {
                "home": {"id": 1538, "name": "Malaysia"},
                "away": {"id": 1571, "name": "Indonesia"},
            }}}),
            external_team_ids={10: "1571", 20: "1538"},
        )
        self.assertEqual(result.classification, FixtureSideClassification.REVERSED)
        self.assertEqual(result.reason, "CANONICAL_PROVIDER_SIDES_REVERSED")
        self.assertFalse(result.is_direction_safe)

    def test_missing_raw_sides_fail_closed_without_capture_identity(self):
        result = assess_fixture_side_consistency(
            side_match(raw_data={}),
            external_team_ids={10: "1571", 20: "1538"},
            capture_raw_data={"response": [{"bookmakers": []}]},
        )
        self.assertEqual(result.classification, FixtureSideClassification.RAW_MISSING)
        self.assertFalse(result.is_direction_safe)

    def test_immutable_capture_identity_can_establish_direction(self):
        result = assess_fixture_side_consistency(
            side_match(raw_data={}),
            external_team_ids={10: "1571", 20: "1538"},
            capture_raw_data={"response": [{"teams": {
                "home": {"id": 1571, "name": "Indonesia"},
                "away": {"id": 1538, "name": "Malaysia"},
            }}]},
        )
        self.assertEqual(result.classification, FixtureSideClassification.CONSISTENT)
        self.assertEqual(result.evidence_source, "CAPTURE_RAW")
        self.assertTrue(result.is_direction_safe)

    def test_unsafe_direction_excludes_1x2_without_swapping_and_keeps_symmetric(self):
        consistency = assess_fixture_side_consistency(
            side_match(raw_data={"api_football": {"teams": {
                "home": {"id": 1538, "name": "Malaysia"},
                "away": {"id": 1571, "name": "Indonesia"},
            }}}),
            external_team_ids={10: "1571", 20: "1538"},
        )
        one_x_two = book(source=SOURCE_API)
        total = book(
            source=SOURCE_API,
            line=Decimal("2.5"),
            prices={"OVER": Decimal("1.9"), "UNDER": Decimal("2.0")},
        )
        btts = make_complete_book(
            match_id=7, market_family="BTTS", line=None, source=SOURCE_API,
            source_label="API", captured_at=CAPTURED, source_updated_at=None,
            prices={"YES": Decimal("1.8"), "NO": Decimal("2.1")},
        )
        books = {row.key: row for row in (one_x_two, total, btts)}
        accepted, excluded = partition_api_books_by_direction_safety(books, consistency)

        self.assertNotIn(one_x_two.key, accepted)
        self.assertIn(one_x_two.key, excluded)
        self.assertIn(total.key, accepted)
        self.assertIn(btts.key, accepted)
        self.assertEqual(one_x_two.prices, {
            "HOME": Decimal("2.00"),
            "DRAW": Decimal("3.00"),
            "AWAY": Decimal("4.00"),
        })

    def test_team_total_is_directional_while_match_total_and_btts_are_symmetric(self):
        self.assertTrue(is_direction_sensitive_market("TEAM_TOTAL", ("OVER", "UNDER")))
        self.assertTrue(is_direction_sensitive_market("TOTALS", ("HOME_OVER", "HOME_UNDER")))
        self.assertFalse(is_direction_sensitive_market("TOTALS", ("OVER", "UNDER")))
        self.assertFalse(is_direction_sensitive_market("BTTS", ("YES", "NO")))

    def test_same_canonical_selection_compares_correctly(self):
        left = book(source=SOURCE_API)
        right = book(source=SOURCE_BETON, prices={
            "HOME": Decimal("2.20"), "DRAW": Decimal("3.10"), "AWAY": Decimal("3.80"),
        })
        rows = compare_books(left, right)
        home = next(row for row in rows if row.selection == "HOME")
        self.assertEqual(len(rows), 3)
        self.assertAlmostEqual(home.raw_odds_delta, -0.2)
        self.assertAlmostEqual(home.raw_odds_ratio, 2 / 2.2)

    def test_different_lines_never_compare(self):
        prices = {"OVER": Decimal("1.90"), "UNDER": Decimal("1.95")}
        left = book(source=SOURCE_API, line=Decimal("2.5"), prices=prices)
        right = book(source=SOURCE_BETON, line=Decimal("3.5"), prices=prices)
        self.assertEqual(compare_books(left, right), [])

    def test_incomplete_books_are_excluded(self):
        incomplete = make_complete_book(
            match_id=1, market_family="BTTS", line=None, source=SOURCE_API,
            source_label="API_CONSENSUS", captured_at=CAPTURED, source_updated_at=None,
            prices={"YES": Decimal("1.8")},
        )
        self.assertIsNone(incomplete)

    def test_proportional_no_vig_normalization_sums_to_one(self):
        complete = book(source=SOURCE_API)
        self.assertAlmostEqual(sum(complete.no_vig.values()), 1.0)
        self.assertAlmostEqual(complete.overround, 1 / 2 + 1 / 3 + 1 / 4)

    def test_arbitrary_api_bookmaker_is_never_silently_chosen(self):
        snapshot = SimpleNamespace(
            match_id=7, captured_at=CAPTURED, source_updated_at=None,
            raw_data={"response": [{"bookmakers": [{
                "id": 99, "name": "Unrelated Book", "bets": [{
                    "id": 1, "name": "Match Winner", "values": [
                        {"value": "Home", "odd": "2"},
                        {"value": "Draw", "odd": "3"},
                        {"value": "Away", "odd": "4"},
                    ],
                }],
            }]}]},
        )
        result = api_books_from_snapshot(snapshot)
        self.assertEqual(next(iter(result.values())).source_label, "API_CONSENSUS")

    def test_stored_1xbet_is_preferred_over_consensus(self):
        books = []
        for identity, name, home in ((8, "1xBet", "2.0"), (99, "Other", "9.0")):
            books.append({
                "id": identity, "name": name, "bets": [{
                    "id": 1, "name": "Match Winner", "values": [
                        {"value": "Home", "odd": home},
                        {"value": "Draw", "odd": "3.0"},
                        {"value": "Away", "odd": "4.0"},
                    ],
                }],
            })
        snapshot = SimpleNamespace(
            match_id=7, captured_at=CAPTURED, source_updated_at=None,
            raw_data={"response": [{"bookmakers": books}]},
        )
        selected = next(iter(api_books_from_snapshot(snapshot).values()))
        self.assertEqual(selected.source_label, "API_1XBET")
        self.assertEqual(selected.prices["HOME"], Decimal("2.0"))

    def test_differing_capture_times_produce_signed_time_delta(self):
        later = datetime(2026, 9, 27, 12, 5, tzinfo=UTC)
        rows = compare_books(book(source=SOURCE_API), book(source=SOURCE_BETON, captured_at=later))
        self.assertTrue(all(row.capture_time_delta_seconds == 300 for row in rows))

    def test_inactive_beton_odds_are_excluded(self):
        market = NormalizedMarket(
            source_market_id="m", source_type_id="29", market_type="BTTS", line=None,
            selections=(
                NormalizedSelection("y", "YES", Decimal("1.8"), 7),
                NormalizedSelection("n", "NO", Decimal("2.0"), 0),
            ),
        )
        event = NormalizedEvent(
            source_event_id="e", source_ext_id=None, kickoff=CAPTURED,
            source_category_id=None, source_champ_id=None,
            home_source_competitor_id="h", away_source_competitor_id="a",
            home_name="Home", away_name="Away", source_event_status=0,
            raw_market_ids=("m",), markets=(market,), raw_competitor_ids=("h", "a"),
            team_order_verified=True,
        )
        fixture = SimpleNamespace(match_id=7)
        resolved = SimpleNamespace(
            classification=MatchClassification.MATCHED_HIGH_CONFIDENCE,
            fixture=fixture,
            event=event,
        )
        self.assertEqual(beton_books_from_matches([resolved], CAPTURED), {})

    def test_resolution_diagnostic_attributes_a_minus_b_to_safe_rule(self):
        market = NormalizedMarket(
            source_market_id="m", source_type_id="1", market_type="1X2", line=None,
            selections=(
                NormalizedSelection("h", "HOME", Decimal("2.0"), 0),
                NormalizedSelection("d", "DRAW", Decimal("3.0"), 0),
                NormalizedSelection("a", "AWAY", Decimal("4.0"), 0),
            ),
        )
        event = NormalizedEvent(
            source_event_id="event-1", source_ext_id=None, kickoff=CAPTURED,
            source_category_id="country", source_champ_id="league",
            home_source_competitor_id="home", away_source_competitor_id="away",
            home_name="Home FC", away_name="Away FC", source_event_status=0,
            raw_market_ids=("m",), markets=(market,), raw_competitor_ids=("home", "away"),
            source_category_name="Ukraine", source_category_iso="UA",
            source_champ_name="League", team_order_verified=True,
        )
        fixture = FixtureCandidate(
            match_id=7, api_football_fixture_id="api-7", kickoff=CAPTURED,
            home_name="Home", away_name="Away", league_name="League",
            country_code="UA", country_name="Ukraine", api_league_id="1",
        )
        resolution = resolve_safe_fixtures([event], [fixture])
        report = beton_resolution_diagnostic(resolution, CAPTURED)

        self.assertEqual(report["safe_ids"], {7})
        self.assertEqual(report["baseline_ids"], set())
        self.assertEqual(report["recovered_ids"], {7})
        self.assertEqual(report["baseline_only_ids"], set())
        row = report["differences"][0]
        self.assertEqual(row["safe_rule"], "CLUB_DESIGNATOR_VARIANT")
        self.assertEqual(row["baseline_reason"], "NO_CREDIBLE_UNIQUE_FIXTURE")
        self.assertTrue(row["cross_source_complete_1x2"])


class CrossSourceCommandSafetyTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        home = Team.objects.create(name="Home")
        away = Team.objects.create(name="Away")
        tournament = Tournament.objects.create(name="League", country_code="UA")
        season = Season.objects.create(tournament=tournament, name="2026")
        match = Match.objects.create(
            home_team=home, away_team=away, tournament=tournament, season=season,
            start_timestamp=datetime(2026, 9, 28, 17, tzinfo=UTC), status="scheduled",
            raw_data={"api_football": {"teams": {
                "home": {"id": 20, "name": "Away"},
                "away": {"id": 10, "name": "Home"},
            }}},
        )
        cls.match = match
        ExternalTeamId.objects.create(
            team=home, provider=ExternalProvider.API_FOOTBALL, external_id="10",
        )
        ExternalTeamId.objects.create(
            team=away, provider=ExternalProvider.API_FOOTBALL, external_id="20",
        )
        ExternalMatchId.objects.create(
            match=match, provider=ExternalProvider.API_FOOTBALL, external_id="fixture-1",
        )
        ApiFootballOddsSnapshot.objects.create(
            match=match, fixture_id="fixture-1", snapshot_label="T24",
            kickoff=match.start_timestamp, captured_at=CAPTURED,
            hours_to_kickoff=29, available=True, bookmaker_count=1, bet_count=1,
            source_updated_at=datetime(2026, 9, 27, 11, tzinfo=UTC),
            raw_data={"response": [{"bookmakers": [{
                "id": 99, "name": "Stored Book", "bets": [{
                    "id": 1, "name": "Match Winner", "values": [
                        {"value": "Home", "odd": "2.0"},
                        {"value": "Draw", "odd": "3.0"},
                        {"value": "Away", "odd": "4.0"},
                    ],
                }, {
                    "id": 5, "name": "Goals Over/Under", "values": [
                        {"value": "Over 2.5", "odd": "1.9"},
                        {"value": "Under 2.5", "odd": "2.0"},
                    ],
                }, {
                    "id": 8, "name": "Both Teams Score", "values": [
                        {"value": "Yes", "odd": "1.8"},
                        {"value": "No", "odd": "2.1"},
                    ],
                }],
            }]}]},
        )

    def test_reversed_fixture_excludes_1x2_and_retains_symmetric_books(self):
        with TemporaryDirectory() as directory:
            output = StringIO()
            call_command(
                "audit_cross_source_odds", date="2026-09-28", examples=20,
                history_root=str(Path(directory) / "missing"), stdout=output,
            )
        rendered = output.getvalue()
        self.assertIn(f"match={self.match.pk}", rendered)
        self.assertIn("canonical=Home vs Away", rendered)
        self.assertIn("provider_raw=Away vs Home", rendered)
        self.assertIn("classification=REVERSED", rendered)
        self.assertIn("direction_safe=False", rendered)
        self.assertIn(
            "API_DIRECTION_UNSAFE reason=CANONICAL_PROVIDER_SIDES_REVERSED",
            rendered,
        )
        self.assertIn("unsafe_directional_books_excluded=1", rendered)
        self.assertIn("API-Football: stored_T24=1 complete_books=2", rendered)
        self.assertNotIn("no_vig_probability_delta_pp=41", rendered)

    def test_command_performs_zero_network_calls_and_zero_writes(self):
        writes = []

        def inspect_sql(execute, sql, params, many, context):
            verb = sql.lstrip().split(None, 1)[0].upper()
            if verb in {"INSERT", "UPDATE", "DELETE", "REPLACE", "CREATE", "ALTER", "DROP"}:
                writes.append(sql)
            return execute(sql, params, many, context)

        with TemporaryDirectory() as directory, patch(
            "requests.sessions.Session.request",
            side_effect=AssertionError("network call attempted"),
        ), connection.execute_wrapper(inspect_sql):
            output = StringIO()
            call_command(
                "audit_cross_source_odds", date="2026-09-28", examples=2,
                history_root=str(Path(directory) / "missing"), stdout=output,
            )
        self.assertEqual(writes, [])
        self.assertIn("external HTTP calls: 0", output.getvalue())
        self.assertIn("database writes: 0", output.getvalue())
