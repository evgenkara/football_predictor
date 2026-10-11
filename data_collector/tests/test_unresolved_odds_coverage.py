from __future__ import annotations

import tempfile
from datetime import date, datetime, timezone
from decimal import Decimal
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from django.core.management import call_command
from django.db import connection
from django.test import TestCase, override_settings

from data_collector.beton_altenar.api_context import build_snapshot_api_context
from data_collector.beton_altenar.matcher import FixtureCandidate, MatchClassification
from data_collector.beton_altenar.safe_resolution import resolve_safe_fixtures
from data_collector.beton_altenar.snapshot_store import BetonSnapshotStore
from data_collector.beton_altenar.types import (
    NormalizedEvent,
    NormalizedMarket,
    NormalizedSelection,
)
from data_collector.beton_altenar.unresolved_coverage import (
    ROOT_CAUSES,
    beton_candidate_diagnostics,
    classify_root_cause,
    oddspapi_candidate_diagnostics,
    recoverability_for,
    root_cause_counts,
)
from data_collector.identity.cross_source_shadow import evaluate_cross_source_identity
from data_collector.management.commands.audit_unresolved_odds_coverage import (
    _apply_cross_source_corroboration,
    _api_coverage,
    _beton_coverage,
    _oddspapi_coverage,
    _one_to_one_conflicts,
    _primary_candidate,
    _primary_candidate_rejection,
    _secondary_candidate_collisions,
)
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


UTC = timezone.utc


def fixture(match_id=1):
    return FixtureCandidate(
        match_id=match_id,
        api_football_fixture_id=f"api-{match_id}",
        kickoff=datetime(2030, 1, 2, 12, tzinfo=UTC),
        home_name="Alpha Club",
        away_name="Beta Club",
        league_name="Test League",
        home_team_id=10,
        away_team_id=20,
        home_api_team_id="101",
        away_api_team_id="202",
    )


def event(
    home="Unsafe Wanderers", away="Wrong United", *, event_id="beton-1",
    markets=(), competition="Test League",
):
    return NormalizedEvent(
        source_event_id=event_id,
        source_ext_id=None,
        kickoff=datetime(2030, 1, 2, 12, tzinfo=UTC),
        source_category_id="cat",
        source_champ_id="champ",
        home_source_competitor_id="h",
        away_source_competitor_id="a",
        home_name=home,
        away_name=away,
        source_event_status=0,
        raw_market_ids=(),
        markets=markets,
        raw_competitor_ids=("h", "a"),
        source_category_name="Testland",
        source_champ_name=competition,
        team_order_verified=True,
    )


class UnresolvedCoveragePureTests(TestCase):
    @staticmethod
    def complete_1x2():
        return (NormalizedMarket(
            source_market_id="m1", source_type_id="1", market_type="1X2", line=None,
            selections=tuple(
                NormalizedSelection(
                    source_odd_id=f"o-{selection}", selection=selection,
                    decimal_price=Decimal(price), odd_status=0,
                )
                for selection, price in (("HOME", "2.0"), ("DRAW", "3.0"), ("AWAY", "4.0"))
            ),
        ),)

    def test_exact_kickoff_unsafe_names_remain_diagnostic_only(self):
        target = fixture()
        source = event()
        resolution = resolve_safe_fixtures([source], [target])
        diagnostics = beton_candidate_diagnostics(target, [source], resolution)
        self.assertEqual(len(diagnostics), 1)
        self.assertEqual(diagnostics[0]["kickoff_delta_seconds"], 0)
        self.assertEqual(
            resolution.safe_results[0].classification,
            MatchClassification.UNMATCHED,
        )
        self.assertNotEqual(
            diagnostics[0]["pair_baseline_classification"],
            MatchClassification.MATCHED_HIGH_CONFIDENCE.value,
        )

    def test_fuzzy_candidate_never_becomes_a_match(self):
        target = fixture()
        source = event(home="Alfa Clob", away="Bta Clob")
        resolution = resolve_safe_fixtures([source], [target])
        before = resolution.safe_fixture_ids
        diagnostics = beton_candidate_diagnostics(target, [source], resolution)
        self.assertTrue(diagnostics)
        self.assertEqual(before, frozenset())
        self.assertEqual(resolution.safe_fixture_ids, frozenset())

    def test_congo_dr_and_congo_republic_are_unsafe_distinct_identities(self):
        target = fixture()
        target = FixtureCandidate(
            **{**target.__dict__, "home_name": "Mauritania U23", "away_name": "Congo DR U23"}
        )
        source = event(home="Mauritania U23", away="Congo Republic U23")
        resolution = resolve_safe_fixtures([source], [target])
        candidate = beton_candidate_diagnostics(target, [source], resolution)[0]
        self.assertTrue(candidate["semantic_identity_conflict"])
        self.assertFalse(candidate["concrete_identity_candidate"])

        odds = oddspapi_candidate_diagnostics(target, [{
            "fixtureId": "odds-congo", "startTime": target.kickoff.isoformat(),
            "participant1Name": "Mauritania U23",
            "participant2Name": "Congo Republic U23",
            "tournamentName": "Test League", "tournamentId": "1",
        }], [target])[0]
        self.assertTrue(odds["semantic_identity_conflict"])

    def test_unrelated_same_kickoff_is_not_recoverable(self):
        target = fixture()
        source = event()
        resolution = resolve_safe_fixtures([source], [target])
        row = _beton_coverage([target], [source], resolution, target.kickoff)[target.match_id]
        label = recoverability_for(
            primary="BETON_EVENT_EXISTS_IDENTITY_UNRESOLVED",
            beton=row,
            oddspapi={
                "concrete_identity_candidate": False,
                "candidate_has_usable_odds": False,
                "unsafe_identity_candidate": False,
                "safe_mapping_available": False,
                "usable": False,
            },
        )
        self.assertFalse(row["concrete_identity_candidate"])
        self.assertEqual(label, "INSUFFICIENT_EVIDENCE")

    def test_candidate_safely_assigned_elsewhere_is_not_recoverable(self):
        target = fixture(match_id=1)
        other = FixtureCandidate(
            **{
                **fixture(match_id=2).__dict__,
                "home_name": "Gamma Club", "away_name": "Delta Club",
                "home_team_id": 30, "away_team_id": 40,
            }
        )
        source = event(home="Gamma Club", away="Delta Club")
        resolution = resolve_safe_fixtures([source], [target, other])
        candidate = beton_candidate_diagnostics(target, [source], resolution)[0]
        self.assertTrue(candidate["assigned_to_different_fixture"])
        self.assertEqual(candidate["safe_resolution_match_id"], other.match_id)
        self.assertFalse(candidate["concrete_identity_candidate"])

    def test_safe_match_without_market_is_source_market_missing(self):
        target = fixture()
        source = event(home="Alpha Club", away="Beta Club")
        resolution = resolve_safe_fixtures([source], [target])
        row = _beton_coverage([target], [source], resolution, target.kickoff)[target.match_id]
        self.assertEqual(row["state"], "SAFE_MATCH_NO_MARKET")
        self.assertEqual(recoverability_for(
            primary="MARKET_MISSING", beton=row,
            oddspapi={
                "concrete_identity_candidate": False,
                "candidate_has_usable_odds": False,
                "unsafe_identity_candidate": False,
                "safe_mapping_available": False,
                "usable": False,
            },
        ), "SOURCE_MARKET_MISSING")

    def test_candidate_complete_market_is_required_for_odds_recovery(self):
        target = fixture()
        source = event(
            home="Alpha Club", away="Beta Club", markets=self.complete_1x2(),
        )
        # Inspect the unresolved candidate directly: market evidence is tied to
        # this exact event and is never inferred from another fixture.
        resolution = resolve_safe_fixtures([source], [target])
        candidate = beton_candidate_diagnostics(target, [source], resolution)[0]
        self.assertTrue(candidate["candidate_has_complete_1x2"])
        self.assertFalse(candidate["candidate_has_complete_total_2_5"])
        self.assertFalse(candidate["candidate_has_complete_btts"])

    def test_exact_multisource_corroboration_is_diagnostic_only(self):
        target = FixtureCandidate(
            **{
                **fixture().__dict__,
                "home_name": "Ittifaq", "away_name": "Al Urooba",
            }
        )
        beton_candidate = {
            "home": "AL Ittifaq", "away": "Al Urooba UAE",
            "competition_compatible": True, "structural_compatible": True,
            "competition_safely_aligned": True,
            "semantic_identity_conflict": False, "assigned_to_different_fixture": False,
            "one_to_one_mapping_conflict": False,
            "candidate_has_complete_1x2": False,
            "candidate_has_complete_total_2_5": False,
            "candidate_has_complete_btts": False,
        }
        odds_candidate = {
            "home": "AL Ittifaq", "away": "Al Urooba UAE",
            "competition_compatible": True, "structural_compatible": True,
            "semantic_identity_conflict": False, "one_to_one_mapping_conflict": False,
            "kickoff_delta_seconds": 0,
            "candidate_has_1x2": False, "candidate_has_total_2_5": False,
            "candidate_has_btts": False,
        }
        beton = {target.match_id: {
            "candidates": [beton_candidate], "concrete_identity_candidate": False,
            "candidate_has_usable_odds": False,
        }}
        odds = {target.match_id: {
            "candidates": [odds_candidate], "concrete_identity_candidate": False,
            "candidate_has_usable_odds": False,
        }}
        _apply_cross_source_corroboration([target], beton, odds)
        self.assertTrue(beton[target.match_id]["multi_source_strong_identity"])
        self.assertTrue(odds[target.match_id]["multi_source_strong_identity"])

    def test_exact_oddspapi_candidate_not_returned_has_no_odds_recovery(self):
        target = fixture()
        cache = {
            "available": True,
            "board": [{
                "fixtureId": "odds-1", "startTime": target.kickoff.isoformat(),
                "participant1Name": target.home_name,
                "participant2Name": target.away_name,
                "tournamentName": target.league_name, "tournamentId": "55",
            }],
            "board_matches": {}, "returned_fixture_ids": set(),
            "cached_tournament_ids": {"55"}, "captured_at": target.kickoff,
        }
        row = _oddspapi_coverage([target], {}, [], cache)[target.match_id]
        candidate = row["candidates"][0]
        self.assertTrue(candidate["candidate_was_queried"])
        self.assertFalse(candidate["candidate_returned_detailed_odds"])
        self.assertFalse(candidate["candidate_has_canonical_quotes"])
        self.assertTrue(row["concrete_identity_candidate"])
        self.assertEqual(recoverability_for(
            primary="ODDSPAPI_EVENT_EXISTS_IDENTITY_UNRESOLVED",
            beton={
                "concrete_identity_candidate": False,
                "candidate_has_usable_odds": False,
                "unsafe_identity_candidate": False,
                "safe_rule_available": False,
                "usable": False,
            },
            oddspapi=row,
        ), "IDENTITY_ONLY_NO_USABLE_ODDS")

    def test_duplicate_source_events_are_ambiguous_not_one_to_one_conflicts(self):
        target = fixture()
        first = event(home="Alpha Club", away="Beta Club", event_id="beton-1")
        second = event(home="Alpha Club", away="Beta Club", event_id="beton-2")
        resolution = resolve_safe_fixtures([first, second], [target])
        row = _beton_coverage([target], [first, second], resolution, target.kickoff)[target.match_id]
        conflicts = _one_to_one_conflicts(target, row, {"candidates": []})
        self.assertEqual(conflicts, [])
        self.assertEqual(
            _primary_candidate_rejection("BETON", row["primary_candidate"], row),
            "AMBIGUOUS",
        )

    def test_1502630_primary_is_ittifaq_not_assigned_unrelated_event(self):
        target = FixtureCandidate(**{
            **fixture(match_id=1502630).__dict__,
            "home_name": "Ittifaq", "away_name": "Al Urooba",
            "league_name": "Presidents Cup",
        })
        other = FixtureCandidate(**{
            **fixture(match_id=99).__dict__,
            "home_name": "AL-Kharitiyat", "away_name": "AL Wakrah",
            "league_name": "Presidents Cup", "home_team_id": 30, "away_team_id": 40,
        })
        correct = event(
            home="AL Ittifaq", away="Al Urooba UAE", event_id="17847126",
            markets=self.complete_1x2(), competition="Presidents Cup",
        )
        unrelated = event(
            home="AL-Kharitiyat", away="AL Wakrah", event_id="17782604",
            competition="Presidents Cup",
        )
        resolution = resolve_safe_fixtures([correct, unrelated], [target, other])
        row = _beton_coverage(
            [target, other], [correct, unrelated], resolution, target.kickoff,
        )[target.match_id]
        primary = row["primary_candidate"]
        self.assertEqual(primary["event_id"], "17847126")
        self.assertEqual(primary["kickoff_delta_seconds"], 0)
        self.assertTrue(primary["competition_compatible"])
        self.assertTrue(primary["candidate_has_complete_1x2"])
        self.assertFalse(primary["assigned_to_different_fixture"])
        self.assertEqual(_one_to_one_conflicts(target, row, {"candidates": []}), [])
        secondary = _secondary_candidate_collisions(target, row, {"candidates": []})
        self.assertEqual([item["source_fixture_id"] for item in secondary], ["17782604"])

    def test_1502481_secondary_events_do_not_conflict_with_primary(self):
        target = FixtureCandidate(**{
            **fixture(match_id=1502481).__dict__,
            "home_name": "JJ Urquiza", "away_name": "Leandro N. Alem",
        })
        leones_target = FixtureCandidate(**{
            **fixture(match_id=1502658).__dict__,
            "home_name": "Leones de Rosario", "away_name": "Lujan",
            "home_team_id": 30, "away_team_id": 40,
        })
        centro_target = FixtureCandidate(**{
            **fixture(match_id=1502657).__dict__,
            "home_name": "Centro Español", "away_name": "Defensores de Cambaceres",
            "home_team_id": 50, "away_team_id": 60,
        })
        correct = event(
            home="Justo Jose de Urquiza", away="Leandro Nicéforo Alem",
            event_id="17787626",
        )
        unrelated = [
            event(home="Leones de Rosario", away="Lujan", event_id="secondary-1"),
            event(home="Centro Español", away="Defensores de Cambaceres", event_id="secondary-2"),
        ]
        fixtures = [target, leones_target, centro_target]
        resolution = resolve_safe_fixtures([correct, *unrelated], fixtures)
        row = _beton_coverage(
            fixtures, [correct, *unrelated], resolution, target.kickoff,
        )[target.match_id]
        primary = row["primary_candidate"]
        self.assertEqual(primary["event_id"], "17787626")
        self.assertFalse(primary["assigned_to_different_fixture"])
        self.assertEqual(_one_to_one_conflicts(target, row, {"candidates": []}), [])
        self.assertEqual(
            len(_secondary_candidate_collisions(target, row, {"candidates": []})),
            2,
        )

    def test_true_primary_one_to_one_conflict_is_preserved(self):
        assigned = fixture(match_id=1)
        target = fixture(match_id=2)
        source = event(home="Alpha Club", away="Beta Club", event_id="shared-S")
        resolution = resolve_safe_fixtures([source], [assigned])
        candidate = beton_candidate_diagnostics(
            target, [source], resolution, limit=None,
        )[0]
        primary = _primary_candidate("BETON", [candidate])
        row = {"candidates": [candidate], "primary_candidate": primary}
        conflicts = _one_to_one_conflicts(target, row, {"candidates": []})
        self.assertEqual(primary["event_id"], "shared-S")
        self.assertTrue(primary["assigned_to_different_fixture"])
        self.assertEqual(
            _primary_candidate_rejection("BETON", primary, row),
            "ONE_TO_ONE_CONFLICT",
        )
        self.assertEqual(len(conflicts), 1)

    def test_oddspapi_not_queried_is_distinct_from_queried_no_odds(self):
        target = fixture()
        unavailable = {
            "available": False, "board": [], "board_matches": {},
            "returned_fixture_ids": set(), "cached_tournament_ids": set(),
            "captured_at": None,
        }
        first = _oddspapi_coverage([target], {}, [], unavailable)[target.match_id]
        self.assertEqual(first["query_state"], "NOT_QUERIED")

        queried = {
            **unavailable,
            "available": True,
            "board_matches": {target.match_id: {
                "local_match_id": target.match_id,
                "fixture_id": "odds-1",
                "tournament_id": "55",
                "global_has_odds": False,
            }},
        }
        second = _oddspapi_coverage([target], {}, [], queried)[target.match_id]
        self.assertEqual(second["query_state"], "QUERIED_NO_ODDS")

    def test_direction_unsafe_1x2_excluded_but_symmetric_markets_usable(self):
        target = fixture()
        snapshot = SimpleNamespace(
            match_id=target.match_id,
            available=True,
            captured_at=datetime(2030, 1, 1, 12, tzinfo=UTC),
            source_updated_at=None,
            raw_data={"response": [{
                "teams": {
                    "home": {"id": 202, "name": "Beta Club"},
                    "away": {"id": 101, "name": "Alpha Club"},
                },
                "bookmakers": [{"id": 1, "name": "1xBet", "bets": [
                    {"id": 1, "name": "Match Winner", "values": [
                        {"value": "Home", "odd": "2.0"},
                        {"value": "Draw", "odd": "3.0"},
                        {"value": "Away", "odd": "4.0"},
                    ]},
                    {"id": 5, "name": "Goals Over/Under", "values": [
                        {"value": "Over 2.5", "odd": "1.9"},
                        {"value": "Under 2.5", "odd": "2.0"},
                    ]},
                    {"id": 8, "name": "Both Teams Score", "values": [
                        {"value": "Yes", "odd": "1.8"},
                        {"value": "No", "odd": "2.1"},
                    ]},
                ]}],
            }]},
        )
        manifest_row = {
            "canonical_home_internal_team_id": 10,
            "canonical_home_name": "Alpha Club",
            "canonical_away_internal_team_id": 20,
            "canonical_away_name": "Beta Club",
            "api_home_team_id": "101",
            "api_away_team_id": "202",
            "raw_home_team_id": "101",
            "raw_home_name": "Alpha Club",
            "raw_away_team_id": "202",
            "raw_away_name": "Beta Club",
        }
        row = _api_coverage(
            [target], {target.match_id: snapshot}, {target.match_id: manifest_row},
        )[target.match_id]
        self.assertIn("DIRECTION_UNSAFE", row["states"])
        self.assertNotIn("HAS_USABLE_1X2", row["states"])
        self.assertIn("HAS_USABLE_TOTAL_2_5", row["states"])
        self.assertIn("HAS_USABLE_BTTS", row["states"])
        self.assertTrue(row["usable"])

    def test_every_none_record_has_one_primary_and_counts_sum(self):
        base_api = {
            "direction_unsafe": False, "unsafe_1x2_present": False,
            "snapshot_present": False,
        }
        cases = [
            ({"query_state": "NOT_QUERIED"}, {"state": "EVENT_NOT_FOUND"}),
            ({"query_state": "UNMATCHED_OR_AMBIGUOUS"}, {"state": "TEAM_IDENTITY_REJECT"}),
            ({"query_state": "QUERIED_NO_ODDS"}, {"state": "SAFE_MATCH_NO_MARKET"}),
        ]
        records = []
        for odds, beton in cases:
            primary, secondary = classify_root_cause(
                api=base_api, oddspapi=odds, beton=beton, asynchronous=False,
            )
            self.assertIn(primary, ROOT_CAUSES)
            self.assertIsInstance(secondary, tuple)
            records.append({"primary_root_cause": primary})
        counts = root_cause_counts(records)
        self.assertEqual(sum(counts.values()), len(records))

    def test_genuinely_missing_requires_positive_capture_evidence(self):
        odds = {"query_state": "QUERIED_NO_ODDS"}
        beton = {"state": "EVENT_NOT_FOUND"}
        primary, _secondary = classify_root_cause(
            api={
                "snapshot_present": True,
                "captured_at": datetime(2030, 1, 1, tzinfo=UTC),
                "direction_unsafe": False,
                "unsafe_1x2_present": False,
            },
            oddspapi=odds,
            beton=beton,
            asynchronous=False,
        )
        self.assertEqual(primary, "SOURCE_GENUINELY_MISSING")
        insufficient, _secondary = classify_root_cause(
            api={
                "snapshot_present": False,
                "captured_at": None,
                "direction_unsafe": False,
                "unsafe_1x2_present": False,
            },
            oddspapi=odds,
            beton=beton,
            asynchronous=False,
        )
        self.assertEqual(insufficient, "INSUFFICIENT_CAPTURE_EVIDENCE")


class UnresolvedCoverageCommandTests(TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.base = Path(self.tempdir.name)
        tournament = Tournament.objects.create(name="Frozen League", country_code="UA")
        season = Season.objects.create(tournament=tournament, name="2030")
        self.home = Team.objects.create(name="Frozen Home")
        self.away = Team.objects.create(name="Frozen Away")
        self.match = Match.objects.create(
            home_team=self.home, away_team=self.away,
            tournament=tournament, season=season,
            start_timestamp=datetime(2030, 1, 2, 12, tzinfo=UTC),
            status="scheduled",
            raw_data={"api_football": {"teams": {
                "home": {"id": 101, "name": "Frozen Home"},
                "away": {"id": 202, "name": "Frozen Away"},
            }, "league": {"name": "Frozen League", "season": 2030}}},
        )
        ExternalMatchId.objects.create(
            match=self.match, provider=ExternalProvider.API_FOOTBALL, external_id="api-frozen",
        )
        ExternalTeamId.objects.create(
            team=self.home, provider=ExternalProvider.API_FOOTBALL, external_id="101",
        )
        ExternalTeamId.objects.create(
            team=self.away, provider=ExternalProvider.API_FOOTBALL, external_id="202",
        )
        ExternalTournamentId.objects.create(
            tournament=tournament, provider=ExternalProvider.API_FOOTBALL, external_id="55",
        )

    def _store_manifest_snapshot(self, root):
        captured = datetime(2030, 1, 1, 8, tzinfo=UTC)
        context = build_snapshot_api_context(
            local_date=date(2030, 1, 2), scope="date:2030-01-02", culture="en-GB",
            timezone_name="Europe/Kyiv", manifest_captured_at=captured,
        )
        return BetonSnapshotStore(root).store(
            {"events": [], "markets": [], "odds": []},
            captured_at=datetime(2030, 1, 1, 8, 0, 2, tzinfo=UTC),
            local_date=date(2030, 1, 2), scope="date:2030-01-02", culture="en-GB",
            timezone_name="Europe/Kyiv", http_status=200, request_params={},
            endpoint_type="date:2030-01-02", api_context=context,
        )

    def _call(self, root, *extra):
        output = StringIO()
        with patch(
            "data_collector.management.commands.audit_unresolved_odds_coverage.HISTORY_ROOT",
            Path(root),
        ), override_settings(BASE_DIR=self.base):
            call_command(
                "audit_unresolved_odds_coverage", "--date", "2030-01-02",
                "--examples", "20", *extra, stdout=output,
            )
        return output.getvalue()

    def _call_shadow(self, root, *extra):
        output = StringIO()
        with patch(
            "data_collector.management.commands.audit_cross_source_identity_shadow.HISTORY_ROOT",
            Path(root),
        ), override_settings(BASE_DIR=self.base):
            call_command(
                "audit_cross_source_identity_shadow", "--date", "2030-01-02",
                "--examples", "20", *extra, stdout=output,
            )
        return output.getvalue()

    def _call_rule_safety(self, root, *extra):
        output = StringIO()
        with patch(
            "data_collector.management.commands.audit_identity_rule_safety.HISTORY_ROOT",
            Path(root),
        ), override_settings(BASE_DIR=self.base):
            call_command(
                "audit_identity_rule_safety", "--date", "2030-01-02",
                "--examples", "20", *extra, stdout=output,
            )
        return output.getvalue()

    def test_manifest_universe_stable_after_match_mutation(self):
        root = self.base / "history"
        self._store_manifest_snapshot(root)
        self.home.name = "Mutated Home"
        self.home.save()
        self.match.home_team = self.away
        self.match.away_team = self.home
        self.match.status = "finished"
        self.match.start_timestamp = datetime(2040, 1, 1, tzinfo=UTC)
        self.match.save()
        rendered = self._call(root)
        self.assertIn("fixture universe: 1", rendered)
        self.assertIn("any-source covered: 0", rendered)
        self.assertIn("NONE: 1", rendered)
        self.assertIn("home=Frozen Home away=Frozen Away", rendered)
        self.assertNotIn("home=Mutated Home", rendered)

    def test_legacy_fails_closed_and_explicit_fallback_is_prominent(self):
        root = self.base / "legacy"
        BetonSnapshotStore(root).store(
            {"events": [], "markets": [], "odds": []},
            captured_at=datetime(2030, 1, 1, 8, tzinfo=UTC),
            local_date=date(2030, 1, 2), scope="date:2030-01-02", culture="en-GB",
            timezone_name="Europe/Kyiv", http_status=200, request_params={},
            endpoint_type="date:2030-01-02",
        )
        closed = self._call(root)
        self.assertIn("status: LEGACY_CONTEXT_MISSING", closed)
        self.assertIn("fixture universe: NOT_AVAILABLE (fail-closed)", closed)
        self.assertNotIn("NON_REPRODUCIBLE_CURRENT_DB_FALLBACK", closed)

        fallback = self._call(root, "--allow-legacy-current-db")
        self.assertIn("NON_REPRODUCIBLE_CURRENT_DB_FALLBACK", fallback)

    def test_command_performs_zero_http_zero_writes_and_no_alias_persistence(self):
        root = self.base / "safe"
        self._store_manifest_snapshot(root)
        writes = []

        def inspect_sql(execute, sql, params, many, context):
            verb = sql.lstrip().split(None, 1)[0].upper()
            if verb in {"INSERT", "UPDATE", "DELETE", "REPLACE", "CREATE", "ALTER", "DROP"}:
                writes.append(sql)
            return execute(sql, params, many, context)

        with patch("requests.sessions.Session.request", side_effect=AssertionError("HTTP attempted")), connection.execute_wrapper(inspect_sql):
            rendered = self._call(root)
        self.assertEqual(writes, [])
        self.assertIn("external HTTP requests: 0", rendered)
        self.assertIn("database writes: 0", rendered)
        self.assertIn("aliases persisted: 0", rendered)
        self.assertIn("production matcher modifications: 0", rendered)
        self.assertIn("PRIMARY ONE-TO-ONE CONFLICTS: 0", rendered)
        self.assertIn("SECONDARY CANDIDATE COLLISIONS: 0", rendered)

    def test_shadow_command_uses_immutable_manifest_and_has_zero_side_effects(self):
        root = self.base / "shadow"
        self._store_manifest_snapshot(root)
        self.home.name = "Mutated Home"
        self.home.save()
        self.match.home_team = self.away
        self.match.away_team = self.home
        self.match.save()
        writes = []

        def inspect_sql(execute, sql, params, many, context):
            verb = sql.lstrip().split(None, 1)[0].upper()
            if verb in {"INSERT", "UPDATE", "DELETE", "REPLACE", "CREATE", "ALTER", "DROP"}:
                writes.append(sql)
            return execute(sql, params, many, context)

        with patch(
            "requests.sessions.Session.request",
            side_effect=AssertionError("HTTP attempted"),
        ), patch(
            "data_collector.management.commands.audit_cross_source_identity_shadow.evaluate_cross_source_identity",
            wraps=evaluate_cross_source_identity,
        ) as evaluator, connection.execute_wrapper(inspect_sql):
            rendered = self._call_shadow(root)

        evaluated_fixture = evaluator.call_args.args[0]
        self.assertEqual(evaluated_fixture.home_name, "Frozen Home")
        self.assertEqual(evaluated_fixture.away_name, "Frozen Away")
        self.assertEqual(writes, [])
        self.assertIn("CROSS-SOURCE IDENTITY SHADOW v0", rendered)
        self.assertIn("reconstruction: IMMUTABLE_CAPTURE_TIME_CONTEXT", rendered)
        self.assertIn("production coverage delta: 0", rendered)
        self.assertIn("external HTTP requests: 0", rendered)
        self.assertIn("database writes: 0", rendered)
        self.assertIn("aliases persisted: 0", rendered)
        self.assertIn("mappings persisted: 0", rendered)

    def test_rule_safety_command_is_manifest_backed_and_has_zero_side_effects(self):
        root = self.base / "rule-safety"
        self._store_manifest_snapshot(root)
        self.home.name = "Mutated Home"
        self.home.save()
        writes = []

        def inspect_sql(execute, sql, params, many, context):
            verb = sql.lstrip().split(None, 1)[0].upper()
            if verb in {"INSERT", "UPDATE", "DELETE", "REPLACE", "CREATE", "ALTER", "DROP"}:
                writes.append(sql)
            return execute(sql, params, many, context)

        with patch(
            "requests.sessions.Session.request",
            side_effect=AssertionError("HTTP attempted"),
        ), patch(
            "data_collector.management.commands.audit_identity_rule_safety.evaluate_cross_source_identity",
            wraps=evaluate_cross_source_identity,
        ) as evaluator, connection.execute_wrapper(inspect_sql):
            rendered = self._call_rule_safety(root)

        evaluated_fixture = evaluator.call_args.args[0]
        self.assertEqual(evaluated_fixture.home_name, "Frozen Home")
        self.assertEqual(writes, [])
        self.assertIn("IDENTITY RULE SAFETY LAB v1", rendered)
        self.assertIn("evidence=PROSPECTIVE", rendered)
        self.assertIn("production coverage delta: 0", rendered)
        self.assertIn("external HTTP requests: 0", rendered)
        self.assertIn("database writes: 0", rendered)
        self.assertIn("aliases persisted: 0", rendered)
        self.assertIn("team mappings persisted: 0", rendered)
